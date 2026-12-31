"""Local and SSH-remote Podman management, host telemetry, and update controls."""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from typing import Any

from .config import Store
from .ssh_mgr import SSHManager

SAFE_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.\-:/@]*$")
SAFE_CONTAINER_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.\-]{0,127}$")
ALLOWED_ACTIONS = {"start", "stop", "restart", "pause", "unpause", "rm", "rm_force"}


def _human_bytes(num: float) -> str:
    n = float(num or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} TB"


class PodmanManager:
    """Controls Podman servers locally (fedora) or over SSH on any tailnet node."""

    def __init__(self, store: Store, ssh_mgr: SSHManager) -> None:
        self.store = store
        self.ssh = ssh_mgr

    def _podman_argv(self, device: dict[str, Any]) -> list[str]:
        node_cfg = self.store.get_node_config(device["id"])
        cfg = self.store.get_config()
        use_sudo = bool(node_cfg.get("use_sudo_podman", cfg.get("ssh", {}).get("use_sudo_podman", False)))
        if use_sudo and not device.get("is_self"):
            return ["sudo", "-n", "podman"]
        return ["podman"]

    def _exec_podman(self, device: dict[str, Any], args: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
        prefix = self._podman_argv(device)
        if device.get("is_self"):
            return subprocess.run(
                prefix + args,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        remote_cmd = " ".join(shlex.quote(a) for a in (prefix + args))
        return self.ssh.run_remote(device, remote_cmd, timeout=timeout)

    def _require_ready(self, device: dict[str, Any]) -> str | None:
        if device.get("is_self"):
            return None
        if not device.get("online"):
            return f"{device['name']} is currently offline."
        return None

    def get_host_overview(self, device: dict[str, Any]) -> dict[str, Any]:
        err = self._require_ready(device)
        if err:
            return {"ok": False, "error": err, "ssh_required": False}

        script = r"""python3 -c '
import json, os, shutil, subprocess, time
def read_first(path):
    try:
        with open(path) as f: return f.read().strip()
    except Exception: return ""
mem = {}
for line in read_first("/proc/meminfo").splitlines():
    parts = line.split()
    if len(parts) >= 2 and parts[1].isdigit():
        mem[parts[0].rstrip(":")] = int(parts[1]) * 1024
load_raw = read_first("/proc/loadavg").split()
uptime_s = float((read_first("/proc/uptime").split() or ["0"])[0])
disk = shutil.disk_usage("/")
os_name = ""
for line in read_first("/etc/os-release").splitlines():
    if line.startswith("PRETTY_NAME="):
        os_name = line.split("=", 1)[1].strip().strip("\"")
        break
print(json.dumps({
    "hostname": os.uname().nodename,
    "kernel": os.uname().release,
    "arch": os.uname().machine,
    "os": os_name or os.uname().sysname,
    "cpus": os.cpu_count() or 1,
    "load": [float(x) for x in load_raw[:3]] if len(load_raw) >= 3 else [0.0, 0.0, 0.0],
    "uptime_seconds": uptime_s,
    "mem_total": mem.get("MemTotal", 0),
    "mem_available": mem.get("MemAvailable", mem.get("MemFree", 0)),
    "disk_total": disk.total,
    "disk_used": disk.used,
    "disk_free": disk.free,
}))
'"""
        if not device.get("is_self"):
            proc = self.ssh.run_remote(device, script, timeout=12)
        else:
            proc = subprocess.run(["bash", "-lc", script], capture_output=True, text=True, timeout=10, check=False)

        if proc.returncode != 0:
            msg = (proc.stderr or proc.stdout).strip()
            needs_ssh = (not device.get("is_self")) and ("permission denied" in msg.lower() or "publickey" in msg.lower())
            return {"ok": False, "error": msg or "Unable to reach host", "ssh_required": needs_ssh}

        metrics: dict[str, Any] = {}
        try:
            metrics = json.loads(proc.stdout.strip().splitlines()[-1])
        except Exception:
            metrics = {}

        mem_total = int(metrics.get("mem_total", 0) or 0)
        mem_avail = int(metrics.get("mem_available", 0) or 0)
        mem_used = max(0, mem_total - mem_avail)
        disk_total = int(metrics.get("disk_total", 0) or 0)
        disk_used = int(metrics.get("disk_used", 0) or 0)

        metrics["mem_used"] = mem_used
        metrics["mem_pct"] = round((mem_used / mem_total) * 100, 1) if mem_total else 0.0
        metrics["disk_pct"] = round((disk_used / disk_total) * 100, 1) if disk_total else 0.0
        metrics["mem_label"] = f"{_human_bytes(mem_used)} / {_human_bytes(mem_total)}"
        metrics["disk_label"] = f"{_human_bytes(disk_used)} / {_human_bytes(disk_total)}"

        if not device.get("is_self"):
            self.store.set_node_config(device["id"], {"ssh_enabled": True})

        ver_proc = self._exec_podman(device, ["--version"], timeout=8)
        podman_available = ver_proc.returncode == 0
        podman_version = ver_proc.stdout.strip() if podman_available else ""

        docker_available = False
        docker_version = ""
        if not podman_available:
            if device.get("is_self"):
                d_proc = subprocess.run(["bash", "-lc", "docker --version 2>/dev/null || true"], capture_output=True, text=True, timeout=6, check=False)
            else:
                d_proc = self.ssh.run_remote(device, "docker --version 2>/dev/null || true", timeout=8)
            dv = (d_proc.stdout or "").strip()
            if dv:
                docker_available = True
                docker_version = dv

        return {
            "ok": True,
            "metrics": metrics,
            "podman_available": podman_available,
            "podman_version": podman_version,
            "podman_error": "" if podman_available else (ver_proc.stderr or ver_proc.stdout).strip(),
            "docker_available": docker_available,
            "docker_version": docker_version,
        }

    def list_containers(self, device: dict[str, Any]) -> dict[str, Any]:
        err = self._require_ready(device)
        if err:
            return {"ok": False, "error": err, "containers": []}
        proc = self._exec_podman(device, ["ps", "-a", "--format", "json"], timeout=15)
        if proc.returncode != 0:
            msg = (proc.stderr or proc.stdout).strip()
            # Graceful Docker fallback for hosts without Podman (e.g. Donut, Katia)
            if "command not found" in msg.lower() or "no such file" in msg.lower():
                d_proc = self.ssh.run_remote(device, "docker ps -a --format '{{json .}}'", timeout=15)
                if d_proc.returncode == 0:
                    d_containers: list[dict[str, Any]] = []
                    for ln in (d_proc.stdout or "").splitlines():
                        ln = ln.strip()
                        if not ln:
                            continue
                        try:
                            c = json.loads(ln)
                        except Exception:
                            continue
                        d_containers.append({
                            "id": str(c.get("ID") or "")[:12],
                            "full_id": str(c.get("ID") or ""),
                            "name": str(c.get("Names") or "").lstrip("/"),
                            "image": str(c.get("Image") or ""),
                            "state": str(c.get("State") or "").lower(),
                            "status": str(c.get("Status") or ""),
                            "created": str(c.get("CreatedAt") or ""),
                            "ports": [p.strip() for p in str(c.get("Ports") or "").split(",") if p.strip()],
                            "labels": {},
                            "auto_update": "",
                            "command": str(c.get("Command") or ""),
                        })
                    return {"ok": True, "runtime": "docker", "containers": d_containers}
            needs_ssh = (not device.get("is_self")) and ("permission denied" in msg.lower() or "publickey" in msg.lower())
            return {"ok": False, "error": msg or "podman ps failed", "ssh_required": needs_ssh, "containers": []}

        raw_txt = proc.stdout.strip() or "[]"
        try:
            raw_list = json.loads(raw_txt)
        except Exception as exc:
            return {"ok": False, "error": f"Failed to parse podman output: {exc}", "containers": []}

        if not isinstance(raw_list, list):
            raw_list = []

        containers: list[dict[str, Any]] = []
        for c in raw_list:
            names = c.get("Names") or c.get("Name") or []
            if isinstance(names, list):
                name = names[0] if names else str(c.get("Id", ""))[:12]
            else:
                name = str(names)
            ports_raw = c.get("Ports") or []
            port_labels: list[str] = []
            if isinstance(ports_raw, list):
                for p in ports_raw:
                    if isinstance(p, dict):
                        hp = p.get("host_port") or p.get("HostPort")
                        cp = p.get("container_port") or p.get("ContainerPort")
                        proto = p.get("protocol") or p.get("Protocol") or "tcp"
                        if hp and cp:
                            port_labels.append(f"{hp}→{cp}/{proto}")
                        elif cp:
                            port_labels.append(f"{cp}/{proto}")
                    else:
                        port_labels.append(str(p))
            cid = str(c.get("Id") or c.get("ID") or "")
            state = str(c.get("State") or "").lower()
            status = str(c.get("Status") or state)
            containers.append({
                "id": cid[:12],
                "full_id": cid,
                "name": name.lstrip("/"),
                "image": str(c.get("Image") or ""),
                "state": state,
                "status": status,
                "created": c.get("CreatedAt") or c.get("Created") or "",
                "ports": port_labels,
                "labels": c.get("Labels") or {},
                "auto_update": str((c.get("Labels") or {}).get("io.containers.autoupdate", "")),
                "command": " ".join(c.get("Command")) if isinstance(c.get("Command"), list) else str(c.get("Command") or ""),
            })
        return {"ok": True, "containers": containers}

    def list_images(self, device: dict[str, Any]) -> dict[str, Any]:
        err = self._require_ready(device)
        if err:
            return {"ok": False, "error": err, "images": []}
        proc = self._exec_podman(device, ["images", "--format", "json"], timeout=15)
        if proc.returncode != 0:
            return {"ok": False, "error": (proc.stderr or proc.stdout).strip(), "images": []}
        try:
            raw_list = json.loads(proc.stdout.strip() or "[]")
        except Exception as exc:
            return {"ok": False, "error": f"Failed to parse images: {exc}", "images": []}
        images: list[dict[str, Any]] = []
        for img in raw_list if isinstance(raw_list, list) else []:
            names = img.get("Names") or img.get("RepoTags") or []
            if isinstance(names, str):
                names = [names]
            size = int(img.get("Size", 0) or 0)
            images.append({
                "id": str(img.get("Id") or "")[:12],
                "names": names,
                "size": size,
                "size_label": _human_bytes(size),
                "created": img.get("CreatedAt") or img.get("Created") or "",
            })
        return {"ok": True, "images": images}

    def get_stats(self, device: dict[str, Any]) -> dict[str, Any]:
        proc = self._exec_podman(device, ["stats", "--no-stream", "--format", "json"], timeout=15)
        if proc.returncode != 0:
            return {"ok": False, "error": (proc.stderr or proc.stdout).strip(), "stats": []}
        try:
            raw_list = json.loads(proc.stdout.strip() or "[]")
        except Exception:
            raw_list = []
        return {"ok": True, "stats": raw_list if isinstance(raw_list, list) else []}

    def container_action(self, device: dict[str, Any], cid: str, action: str) -> dict[str, Any]:
        if not SAFE_CONTAINER_ID_RE.match(cid):
            return {"ok": False, "error": "Invalid container identifier"}
        if action not in ALLOWED_ACTIONS:
            return {"ok": False, "error": f"Unsupported action: {action}"}
        if action == "rm_force":
            args = ["rm", "-f", cid]
        else:
            args = [action, cid]
        proc = self._exec_podman(device, args, timeout=30)
        if proc.returncode != 0:
            return {"ok": False, "error": (proc.stderr or proc.stdout).strip()}
        return {"ok": True, "output": proc.stdout.strip()}

    def container_logs(self, device: dict[str, Any], cid: str, tail: int = 200) -> dict[str, Any]:
        if not SAFE_CONTAINER_ID_RE.match(cid):
            return {"ok": False, "error": "Invalid container identifier"}
        tail = max(10, min(int(tail), 2000))
        proc = self._exec_podman(device, ["logs", "--tail", str(tail), cid], timeout=20)
        combined = proc.stdout + (("\n" + proc.stderr) if proc.stderr else "")
        if proc.returncode != 0 and not combined.strip():
            return {"ok": False, "error": "Failed to fetch logs"}
        return {"ok": True, "logs": combined}

    def container_inspect(self, device: dict[str, Any], cid: str) -> dict[str, Any]:
        if not SAFE_CONTAINER_ID_RE.match(cid):
            return {"ok": False, "error": "Invalid container identifier"}
        proc = self._exec_podman(device, ["inspect", cid], timeout=15)
        if proc.returncode != 0:
            return {"ok": False, "error": (proc.stderr or proc.stdout).strip()}
        try:
            data = json.loads(proc.stdout)
        except Exception:
            data = proc.stdout
        return {"ok": True, "inspect": data}

    def pull_image(self, device: dict[str, Any], image: str) -> dict[str, Any]:
        image = image.strip()
        if not image or not SAFE_NAME_RE.match(image):
            return {"ok": False, "error": "Invalid image reference"}
        proc = self._exec_podman(device, ["pull", image], timeout=180)
        if proc.returncode != 0:
            return {"ok": False, "error": (proc.stderr or proc.stdout).strip()}
        return {"ok": True, "output": (proc.stdout + "\n" + proc.stderr).strip()}

    def run_container(self, device: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        name = str(payload.get("name") or "").strip()
        image = str(payload.get("image") or "").strip()
        if not image or not SAFE_NAME_RE.match(image):
            return {"ok": False, "error": "Valid container image is required"}
        if name and not SAFE_CONTAINER_ID_RE.match(name):
            return {"ok": False, "error": "Invalid container name"}

        args = ["run", "-d"]
        if name:
            args += ["--name", name]

        restart = str(payload.get("restart") or "unless-stopped").strip()
        if restart in ("no", "always", "on-failure", "unless-stopped"):
            args += ["--restart", restart]

        if payload.get("auto_update"):
            args += ["--label", "io.containers.autoupdate=registry"]

        for pmap in payload.get("ports") or []:
            pm = str(pmap).strip()
            if pm and re.match(r"^[0-9a-zA-Z.:\-/]+$", pm):
                args += ["-p", pm]

        for vol in payload.get("volumes") or []:
            v = str(vol).strip()
            if v and "\n" not in v and "\x00" not in v:
                args += ["-v", v]

        for env in payload.get("env") or []:
            e = str(env).strip()
            if e and "=" in e and "\n" not in e and "\x00" not in e:
                args += ["-e", e]

        args.append(image)
        proc = self._exec_podman(device, args, timeout=180)
        if proc.returncode != 0:
            return {"ok": False, "error": (proc.stderr or proc.stdout).strip()}
        return {"ok": True, "container_id": proc.stdout.strip()[:12], "output": proc.stdout.strip()}

    def prune_images(self, device: dict[str, Any]) -> dict[str, Any]:
        proc = self._exec_podman(device, ["image", "prune", "-f"], timeout=60)
        if proc.returncode != 0:
            return {"ok": False, "error": (proc.stderr or proc.stdout).strip()}
        return {"ok": True, "output": (proc.stdout + "\n" + proc.stderr).strip()}

    def auto_update(self, device: dict[str, Any], dry_run: bool = True) -> dict[str, Any]:
        args = ["auto-update", "--dry-run"] if dry_run else ["auto-update"]
        proc = self._exec_podman(device, args, timeout=180)
        out = (proc.stdout + "\n" + proc.stderr).strip()
        return {"ok": proc.returncode == 0, "dry_run": dry_run, "output": out or "(no auto-update units found)"}

    def system_updates(self, device: dict[str, Any], apply: bool = False) -> dict[str, Any]:
        err = self._require_ready(device)
        if err:
            return {"ok": False, "error": err}
        if not apply:
            cmd = (
                "if command -v apt-get >/dev/null; then "
                "apt list --upgradable 2>/dev/null | grep -v '^Listing' || true; "
                "elif command -v dnf >/dev/null; then "
                "dnf check-update -q 2>/dev/null || true; "
                "else echo 'No supported package manager (apt/dnf)'; fi"
            )
            timeout = 45
        else:
            cmd = (
                "if command -v apt-get >/dev/null; then "
                "sudo -n apt-get update && sudo -n DEBIAN_FRONTEND=noninteractive apt-get upgrade -y; "
                "elif command -v dnf >/dev/null; then "
                "sudo -n dnf upgrade -y; "
                "else echo 'No supported package manager'; exit 1; fi"
            )
            timeout = 300
        proc = self.ssh.run_remote(device, cmd, timeout=timeout)
        out = (proc.stdout + "\n" + proc.stderr).strip()
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip() and not ln.startswith("Last metadata")]
        return {
            "ok": proc.returncode == 0 or (not apply and proc.returncode == 100),
            "apply": apply,
            "count": len(lines) if not apply else None,
            "output": out or ("System is up to date." if not apply else "Done."),
        }
