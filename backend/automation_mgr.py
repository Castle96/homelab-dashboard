"""Batch fleet command runner, stack actions, and scheduled auto-update/automation policies."""

from __future__ import annotations

import concurrent.futures
import datetime
import json
import os
import threading
import time
import uuid
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable

from .config import DATA_DIR, Store
from .podman_mgr import PodmanManager
from .proxmox_mgr import ProxmoxManager
from .ssh_mgr import SSHManager

AUTOMATIONS_PATH = DATA_DIR / "automations.json"

PRESET_COMMANDS: dict[str, dict[str, str]] = {
    "health": {
        "label": "System Health (uptime, RAM, disk)",
        "command": "echo '=== UPTIME ==='; uptime; echo '=== MEMORY ==='; free -h; echo '=== DISK ==='; df -h /",
    },
    "containers": {
        "label": "Container Status (Podman / Docker)",
        "command": "if command -v podman >/dev/null; then podman ps -a --format 'table {{.Names}}\t{{.Status}}\t{{.Image}}'; elif command -v docker >/dev/null; then docker ps -a --format 'table {{.Names}}\t{{.Status}}\t{{.Image}}'; else echo 'No container runtime'; fi",
    },
    "tailscale": {
        "label": "Tailscale Status",
        "command": "tailscale status 2>&1 || true",
    },
    "os_updates": {
        "label": "Check OS Updates (dry-run)",
        "command": "if command -v apt-get >/dev/null; then apt list --upgradable 2>/dev/null | grep -v '^Listing' || echo 'Up to date'; elif command -v dnf >/dev/null; then dnf check-update -q 2>/dev/null || echo 'Up to date'; fi",
    },
    "disk_top": {
        "label": "Largest Dirs in $HOME",
        "command": "du -sh ~/* 2>/dev/null | sort -hr | head -n 12",
    },
    "podman_au_dry": {
        "label": "Podman Auto-Update (dry-run)",
        "command": "if command -v podman >/dev/null; then podman auto-update --dry-run 2>&1; else echo 'Podman not installed'; fi",
    },
}

DEFAULT_POLICIES: list[dict[str, Any]] = [
    {
        "id": "pol-os-check",
        "name": "Daily OS Update Check",
        "type": "os_update_check",
        "enabled": True,
        "schedule": {"mode": "daily", "hour": 6, "minute": 0, "weekday": 0, "interval_hours": 24},
        "targets": ["__all_ssh__"],
        "command": "",
        "meta": {},
        "last_run": 0,
        "last_status": "never",
        "last_summary": "",
    },
    {
        "id": "pol-podman-au-dry",
        "name": "Daily Podman Auto-Update Check",
        "type": "podman_auto_update_dry",
        "enabled": True,
        "schedule": {"mode": "daily", "hour": 6, "minute": 15, "weekday": 0, "interval_hours": 24},
        "targets": ["__all_ssh__"],
        "command": "",
        "meta": {},
        "last_run": 0,
        "last_status": "never",
        "last_summary": "",
    },
    {
        "id": "pol-podman-au-apply",
        "name": "Weekly Podman Auto-Update Apply",
        "type": "podman_auto_update_apply",
        "enabled": False,
        "schedule": {"mode": "weekly", "hour": 3, "minute": 30, "weekday": 6, "interval_hours": 168},
        "targets": ["__all_ssh__"],
        "command": "",
        "meta": {},
        "last_run": 0,
        "last_status": "never",
        "last_summary": "",
    },
    {
        "id": "pol-ha-snapshot",
        "name": "Weekly Home Assistant Snapshot (carl)",
        "type": "proxmox_snapshot",
        "enabled": False,
        "schedule": {"mode": "weekly", "hour": 2, "minute": 0, "weekday": 6, "interval_hours": 168},
        "targets": [],
        "command": "",
        "meta": {"pve_node": "Carl", "guest_type": "qemu", "vmid": 100, "snap_prefix": "auto-ha"},
        "last_run": 0,
        "last_status": "never",
        "last_summary": "",
    },
]


def compute_next_run(policy: dict[str, Any], now: float | None = None) -> float:
    ts = now if now is not None else time.time()
    sched = policy.get("schedule") or {}
    mode = sched.get("mode", "daily")
    last_run = float(policy.get("last_run") or 0)
    if mode == "interval":
        iv = max(1, int(sched.get("interval_hours") or 24)) * 3600
        return (last_run + iv) if last_run else (ts + iv)

    dt = datetime.datetime.fromtimestamp(ts)
    hour = max(0, min(23, int(sched.get("hour") or 6)))
    minute = max(0, min(59, int(sched.get("minute") or 0)))

    if mode == "weekly":
        weekday = int(sched.get("weekday") or 0) % 7  # 0=Mon..6=Sun
        days_ahead = (weekday - dt.weekday()) % 7
        cand = dt.replace(hour=hour, minute=minute, second=0, microsecond=0) + datetime.timedelta(days=days_ahead)
        if cand.timestamp() <= ts:
            cand += datetime.timedelta(days=7)
        return cand.timestamp()

    cand = dt.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if cand.timestamp() <= ts:
        cand += datetime.timedelta(days=1)
    return cand.timestamp()


class AutomationManager:
    """Runs batch fleet commands and scheduled homelab automation policies."""

    def __init__(
        self,
        store: Store,
        ssh: SSHManager,
        podman: PodmanManager,
        proxmox: ProxmoxManager,
        get_devices: Callable[[], list[dict[str, Any]]],
        publish: Callable[[str, dict[str, Any]], None],
        monitoring: Any = None,
    ) -> None:
        self.store = store
        self.ssh = ssh
        self.podman = podman
        self.proxmox = proxmox
        self.get_devices = get_devices
        self.publish = publish
        self.monitoring = monitoring
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.state = self._load()

    def _load(self) -> dict[str, Any]:
        if AUTOMATIONS_PATH.exists():
            try:
                data = json.loads(AUTOMATIONS_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict) and "policies" in data:
                    data.setdefault("runs", [])
                    return data
            except Exception:
                pass
        data = {"policies": deepcopy(DEFAULT_POLICIES), "runs": []}
        self._save(data)
        return data

    def _save(self, data: dict[str, Any] | None = None) -> None:
        AUTOMATIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
        payload = data if data is not None else self.state
        tmp = AUTOMATIONS_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp, AUTOMATIONS_PATH)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="automation-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._stop.wait(timeout=30)
            if self._stop.is_set():
                break
            now = time.time()
            due: list[str] = []
            with self._lock:
                for p in self.state.get("policies", []):
                    if not p.get("enabled"):
                        continue
                    nxt = float(p.get("next_run") or 0)
                    if nxt == 0:
                        p["next_run"] = compute_next_run(p, now)
                        self._save()
                    elif now >= nxt:
                        due.append(p["id"])
            for pid in due:
                try:
                    self.run_policy(pid, trigger="schedule")
                except Exception as exc:
                    self.store.add_event("error", "automation", f"Scheduled policy {pid} failed: {exc}")

    def list_data(self) -> dict[str, Any]:
        with self._lock:
            now = time.time()
            policies = []
            for p in self.state.get("policies", []):
                cp = deepcopy(p)
                if not cp.get("next_run"):
                    cp["next_run"] = compute_next_run(cp, now)
                policies.append(cp)
            return {
                "ok": True,
                "policies": policies,
                "runs": deepcopy(self.state.get("runs", [])[:40]),
                "presets": PRESET_COMMANDS,
            }

    def upsert_policy(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            pid = str(payload.get("id") or f"pol-{uuid.uuid4().hex[:8]}").strip()
            existing = next((p for p in self.state["policies"] if p["id"] == pid), None)
            sched_in = payload.get("schedule") or {}
            schedule = {
                "mode": str(sched_in.get("mode") or "daily"),
                "hour": max(0, min(23, int(sched_in.get("hour", 6)))),
                "minute": max(0, min(59, int(sched_in.get("minute", 0)))),
                "weekday": max(0, min(6, int(sched_in.get("weekday", 0)))),
                "interval_hours": max(1, min(720, int(sched_in.get("interval_hours", 24)))),
            }
            record = {
                "id": pid,
                "name": str(payload.get("name") or "New Policy").strip()[:80],
                "type": str(payload.get("type") or "fleet_command").strip(),
                "enabled": bool(payload.get("enabled", True)),
                "schedule": schedule,
                "targets": list(payload.get("targets") or []),
                "command": str(payload.get("command") or ""),
                "meta": dict(payload.get("meta") or {}),
                "last_run": existing.get("last_run", 0) if existing else 0,
                "last_status": existing.get("last_status", "never") if existing else "never",
                "last_summary": existing.get("last_summary", "") if existing else "",
            }
            record["next_run"] = compute_next_run(record)
            if existing:
                idx = self.state["policies"].index(existing)
                self.state["policies"][idx] = record
            else:
                self.state["policies"].append(record)
            self._save()
            return deepcopy(record)

    def toggle_policy(self, pid: str, enabled: bool) -> dict[str, Any]:
        with self._lock:
            p = next((x for x in self.state["policies"] if x["id"] == pid), None)
            if not p:
                return {"ok": False, "error": "Policy not found"}
            p["enabled"] = bool(enabled)
            p["next_run"] = compute_next_run(p)
            self._save()
            return {"ok": True, "policy": deepcopy(p)}

    def delete_policy(self, pid: str) -> dict[str, Any]:
        with self._lock:
            before = len(self.state["policies"])
            self.state["policies"] = [p for p in self.state["policies"] if p["id"] != pid]
            if len(self.state["policies"]) == before:
                return {"ok": False, "error": "Policy not found"}
            self._save()
            return {"ok": True}

    def _resolve_targets(self, target_ids: list[str]) -> list[dict[str, Any]]:
        devs = self.get_devices()
        if not target_ids or "__all_ssh__" in target_ids:
            return [d for d in devs if d.get("online") and (d.get("is_self") or d.get("ssh_enabled"))]
        if "__all_online__" in target_ids:
            return [d for d in devs if d.get("online")]
        wanted = set(target_ids)
        return [d for d in devs if d["id"] in wanted or d.get("short_name") in wanted]

    def run_fleet_command(self, target_ids: list[str], command: str, timeout: int = 45) -> dict[str, Any]:
        command = command.strip()
        if not command:
            return {"ok": False, "error": "Command cannot be empty"}
        targets = self._resolve_targets(target_ids)
        if not targets:
            return {"ok": False, "error": "No online SSH-linked target nodes selected"}

        def _run_one(dev: dict[str, Any]) -> dict[str, Any]:
            started = time.monotonic()
            if not dev.get("online"):
                return {"device_id": dev["id"], "device_name": dev["name"], "ok": False, "exitcode": -1, "output": "Device offline", "duration_ms": 0}
            if not dev.get("is_self") and not dev.get("ssh_enabled"):
                return {"device_id": dev["id"], "device_name": dev["name"], "ok": False, "exitcode": -1, "output": "SSH not linked", "duration_ms": 0}
            try:
                proc = self.ssh.run_remote(dev, command, timeout=timeout)
                out = (proc.stdout + (("\n" + proc.stderr) if proc.stderr else "")).strip()
                return {
                    "device_id": dev["id"],
                    "device_name": dev["name"],
                    "ok": proc.returncode == 0,
                    "exitcode": proc.returncode,
                    "output": out or "(no output)",
                    "duration_ms": round((time.monotonic() - started) * 1000, 1),
                }
            except Exception as exc:
                return {
                    "device_id": dev["id"],
                    "device_name": dev["name"],
                    "ok": False,
                    "exitcode": -1,
                    "output": str(exc),
                    "duration_ms": round((time.monotonic() - started) * 1000, 1),
                }

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(targets))) as ex:
            results = list(ex.map(_run_one, targets))

        ok_count = sum(1 for r in results if r["ok"])
        run_rec = {
            "id": f"cmd-{int(time.time())}-{uuid.uuid4().hex[:5]}",
            "ts": time.time(),
            "policy_id": "",
            "name": command[:60],
            "trigger": "manual",
            "ok": ok_count == len(results),
            "ok_count": ok_count,
            "total": len(results),
            "results": results,
        }
        with self._lock:
            self.state["runs"].insert(0, run_rec)
            self.state["runs"] = self.state["runs"][:80]
            self._save()
        ev = self.store.add_event(
            "success" if run_rec["ok"] else "warning",
            "automation",
            f"Fleet command finished ({ok_count}/{len(results)} ok): {command[:48]}",
        )
        self.publish("event", ev)
        return {"ok": True, "run": run_rec}

    def run_fleet_update_check(self) -> dict[str, Any]:
        targets = [d for d in self.get_devices() if d.get("online") and (d.get("is_self") or d.get("ssh_enabled"))]
        results = []
        for dev in targets:
            res = self.podman.system_updates(dev, apply=False)
            row = {
                "device_id": dev["id"],
                "device_name": dev["name"],
                "ok": bool(res.get("ok")),
                "count": int(res.get("count") or 0),
                "output": str(res.get("output") or ""),
            }
            results.append(row)
            # Ping/notify when updates are available (monitoring manager handles dedupe/cooldown)
            try:
                if self.monitoring and row["ok"] and row["count"] > 0:
                    self.monitoring.notify_update_available(dev, row["count"], row["output"])
            except Exception:
                pass
        pending = sum(1 for r in results if r.get("ok") and (r.get("count") or 0) > 0)
        return {"ok": True, "results": results, "checked_at": time.time(), "pending_hosts": pending}

    def run_policy(self, pid: str, trigger: str = "manual") -> dict[str, Any]:
        with self._lock:
            pol = next((p for p in self.state["policies"] if p["id"] == pid), None)
            if not pol:
                return {"ok": False, "error": "Policy not found"}
            pol_copy = deepcopy(pol)

        ptype = pol_copy["type"]
        results: list[dict[str, Any]] = []
        if ptype == "os_update_check":
            for dev in self._resolve_targets(pol_copy.get("targets") or []):
                r = self.podman.system_updates(dev, apply=False)
                count = int(r.get("count") or 0)
                results.append({"device_name": dev["name"], "device_id": dev["id"], "ok": bool(r.get("ok")), "count": count, "output": f"{count} upgradable\n{r.get('output', '')}".strip()})
                try:
                    if self.monitoring and r.get("ok") and count > 0:
                        self.monitoring.notify_update_available(dev, count, str(r.get("output") or ""))
                except Exception:
                    pass
        elif ptype == "os_update_apply":
            for dev in self._resolve_targets(pol_copy.get("targets") or []):
                r = self.podman.system_updates(dev, apply=True)
                results.append({"device_name": dev["name"], "ok": bool(r.get("ok")), "output": str(r.get("output") or "")})
        elif ptype == "podman_auto_update_dry":
            for dev in self._resolve_targets(pol_copy.get("targets") or []):
                if dev.get("runtime") != "podman" and not dev.get("is_self"):
                    continue
                r = self.podman.auto_update(dev, dry_run=True)
                results.append({"device_name": dev["name"], "ok": bool(r.get("ok")), "output": str(r.get("output") or "")})
        elif ptype == "podman_auto_update_apply":
            for dev in self._resolve_targets(pol_copy.get("targets") or []):
                if dev.get("runtime") != "podman" and not dev.get("is_self"):
                    continue
                r = self.podman.auto_update(dev, dry_run=False)
                results.append({"device_name": dev["name"], "ok": bool(r.get("ok")), "output": str(r.get("output") or "")})
        elif ptype == "proxmox_snapshot":
            meta = pol_copy.get("meta") or {}
            devs = self.get_devices()
            carl = next((d for d in devs if d.get("pve_configured") or d.get("short_name", "").lower() == "carl"), None)
            if not carl:
                results.append({"device_name": "carl", "ok": False, "output": "Proxmox host not found"})
            else:
                snap_name = f"{meta.get('snap_prefix', 'auto')}-{time.strftime('%Y%m%d-%H%M')}"
                r = self.proxmox.create_snapshot(
                    carl,
                    str(meta.get("pve_node") or "Carl"),
                    str(meta.get("guest_type") or "qemu"),
                    int(meta.get("vmid") or 100),
                    snap_name,
                    description=f"Automated snapshot ({pol_copy['name']})",
                )
                results.append({"device_name": f"carl/{meta.get('guest_type', 'qemu')}/{meta.get('vmid', 100)}", "ok": bool(r.get("ok")), "output": str(r.get("upid") or r.get("error") or snap_name)})
        elif ptype == "fleet_command":
            cmd_res = self.run_fleet_command(pol_copy.get("targets") or [], pol_copy.get("command") or "uptime")
            results = (cmd_res.get("run") or {}).get("results", [])

        ok_count = sum(1 for r in results if r.get("ok"))
        total = len(results)
        ok_all = total > 0 and ok_count == total
        summary = f"{ok_count}/{total} succeeded" if total else "No matching targets"

        run_rec = {
            "id": f"run-{int(time.time())}-{uuid.uuid4().hex[:5]}",
            "ts": time.time(),
            "policy_id": pid,
            "name": pol_copy["name"],
            "trigger": trigger,
            "ok": ok_all,
            "ok_count": ok_count,
            "total": total,
            "results": results,
        }
        with self._lock:
            p = next((x for x in self.state["policies"] if x["id"] == pid), None)
            if p:
                p["last_run"] = run_rec["ts"]
                p["last_status"] = "ok" if ok_all else ("partial" if ok_count > 0 else "error")
                p["last_summary"] = summary
                p["next_run"] = compute_next_run(p, run_rec["ts"])
            self.state["runs"].insert(0, run_rec)
            self.state["runs"] = self.state["runs"][:80]
            self._save()

        ev = self.store.add_event(
            "success" if ok_all else "warning",
            "automation",
            f"Policy '{pol_copy['name']}' ({trigger}): {summary}",
        )
        self.publish("event", ev)
        return {"ok": True, "run": run_rec}
