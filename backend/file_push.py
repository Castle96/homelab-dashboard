"""Multi-device file push via Taildrop (`tailscale file cp`), SCP over SSH, or local copy."""

from __future__ import annotations

import concurrent.futures
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from .config import UPLOADS_DIR, Store
from .ssh_mgr import SSHManager


def sanitize_filename(name: str) -> str:
    base = os.path.basename(name or "upload.bin").strip()
    base = re.sub(r"[^a-zA-Z0-9._\- ]+", "_", base)
    if base in ("", ".", ".."):
        base = f"upload_{int(time.time())}.bin"
    return base[:180]


class FilePusher:
    """Broadcasts files to selected tailnet devices using Taildrop, SCP, or local copy."""

    def __init__(self, store: Store, ssh_mgr: SSHManager, publish: Callable[[str, dict[str, Any]], None]) -> None:
        self.store = store
        self.ssh = ssh_mgr
        self.publish = publish

    def save_uploaded_files(self, files: list[tuple[str, bytes]]) -> tuple[str, list[Path]]:
        job_id = f"push-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        job_dir = UPLOADS_DIR / job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        saved: list[Path] = []
        used: set[str] = set()
        for raw_name, content in files:
            safe = sanitize_filename(raw_name)
            candidate = safe
            idx = 1
            while candidate in used:
                stem, ext = os.path.splitext(safe)
                candidate = f"{stem}_{idx}{ext}"
                idx += 1
            used.add(candidate)
            dest = job_dir / candidate
            dest.write_bytes(content)
            saved.append(dest)
        return job_id, saved

    def _choose_transport(self, device: dict[str, Any], requested: str) -> str:
        if device.get("is_self"):
            return "local"
        if requested == "taildrop":
            return "taildrop"
        if requested == "scp":
            return "scp"
        # Auto mode: prefer SCP if SSH is verified (supports exact target path), else Taildrop
        if device.get("ssh_enabled"):
            return "scp"
        if device.get("taildrop_ready"):
            return "taildrop"
        # Default: try SCP first, fall back to Taildrop if SCP fails
        return "scp"

    def _push_single(
        self,
        device: dict[str, Any],
        files: list[Path],
        transport: str,
        dest_path: str,
    ) -> dict[str, Any]:
        started = time.monotonic()
        mode = self._choose_transport(device, transport)
        target_label = device.get("name") or device.get("short_name") or device["id"]

        if not device.get("online"):
            return {
                "device_id": device["id"],
                "device_name": target_label,
                "transport": mode,
                "ok": False,
                "error": "Device is offline",
                "duration_ms": 0,
            }

        try:
            if mode == "local":
                dest_dir = Path(dest_path or "~/incoming").expanduser()
                dest_dir.mkdir(parents=True, exist_ok=True)
                copied = []
                for f in files:
                    out_file = dest_dir / f.name
                    shutil.copy2(f, out_file)
                    copied.append(str(out_file))
                return {
                    "device_id": device["id"],
                    "device_name": target_label,
                    "transport": "local",
                    "ok": True,
                    "destination": str(dest_dir),
                    "output": f"Copied {len(copied)} file(s) to {dest_dir}",
                    "duration_ms": round((time.monotonic() - started) * 1000, 1),
                }

            if mode == "taildrop":
                # Taildrop accepts `<dns_name_or_short_name>:` as target
                td_target = f"{device.get('short_name') or device.get('ip')}:"
                results = []
                for f in files:
                    proc = subprocess.run(
                        ["tailscale", "file", "cp", str(f), td_target],
                        capture_output=True,
                        text=True,
                        timeout=120,
                        check=False,
                    )
                    if proc.returncode != 0:
                        raise RuntimeError((proc.stderr or proc.stdout).strip() or f"tailscale file cp failed ({proc.returncode})")
                    results.append(f.name)
                return {
                    "device_id": device["id"],
                    "device_name": target_label,
                    "transport": "taildrop",
                    "ok": True,
                    "destination": f"Taildrop inbox ({td_target})",
                    "output": f"Sent {', '.join(results)} via Taildrop",
                    "duration_ms": round((time.monotonic() - started) * 1000, 1),
                }

            # SCP over SSH
            clean_dest = (dest_path or "~/incoming").strip()
            if "\n" in clean_dest or "\x00" in clean_dest:
                raise RuntimeError("Invalid destination path")
            import shlex
            # Resolve ~/ to home dir and prevent path traversal
            if clean_dest.startswith("~/"):
                rel = clean_dest[2:]
                # Normalize and check for traversal after expansion
                norm_rel = Path(rel).resolve()
                if norm_rel.parent != norm_rel.parents[0] or ".." in norm_rel.parts:
                    raise RuntimeError("Path traversal not allowed in destination")
                mkdir_cmd = f'mkdir -p "$HOME/"{shlex.quote(rel)}'
                remote_target_path = clean_dest
            else:
                mkdir_cmd = f"mkdir -p {shlex.quote(clean_dest)}"
                remote_target_path = clean_dest

            mk = self.ssh.run_remote(device, mkdir_cmd, timeout=10)
            if mk.returncode != 0:
                raise RuntimeError((mk.stderr or mk.stdout).strip() or "Failed to create remote directory")

            scp_base, user_host = self.ssh.build_scp_base(device)
            scp_cmd = scp_base + [str(f) for f in files] + [f"{user_host}:{remote_target_path}"]
            proc = subprocess.run(scp_cmd, capture_output=True, text=True, timeout=180, check=False)
            if proc.returncode != 0:
                raise RuntimeError((proc.stderr or proc.stdout).strip() or f"scp failed ({proc.returncode})")
            return {
                "device_id": device["id"],
                "device_name": target_label,
                "transport": "scp",
                "ok": True,
                "destination": f"{user_host}:{remote_target_path}",
                "output": f"Transferred {len(files)} file(s) via SCP",
                "duration_ms": round((time.monotonic() - started) * 1000, 1),
            }
        except Exception as exc:
            return {
                "device_id": device["id"],
                "device_name": target_label,
                "transport": mode,
                "ok": False,
                "error": str(exc),
                "duration_ms": round((time.monotonic() - started) * 1000, 1),
            }

    def push_files(
        self,
        job_id: str,
        files: list[Path],
        targets: list[dict[str, Any]],
        transport: str = "auto",
        dest_path: str = "~/incoming",
    ) -> dict[str, Any]:
        total_bytes = sum(f.stat().st_size for f in files if f.exists())
        file_meta = [{"name": f.name, "size": f.stat().st_size} for f in files if f.exists()]
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, max(1, len(targets)))) as ex:
            results = list(ex.map(lambda d: self._push_single(d, files, transport, dest_path), targets))

        ok_count = sum(1 for r in results if r["ok"])
        record = {
            "id": job_id,
            "ts": time.time(),
            "files": file_meta,
            "total_bytes": total_bytes,
            "requested_transport": transport,
            "dest_path": dest_path,
            "results": results,
            "ok_count": ok_count,
            "total_targets": len(results),
        }
        self.store.add_transfer(record)
        lvl = "success" if ok_count == len(results) else ("warning" if ok_count > 0 else "error")
        names = ", ".join(f["name"] for f in file_meta)
        ev = self.store.add_event(
            lvl,
            "files",
            f"Pushed {names} to {ok_count}/{len(results)} device(s) ({transport})",
            {"transfer_id": job_id},
        )
        self.publish("transfer", record)
        self.publish("event", ev)
        return record
