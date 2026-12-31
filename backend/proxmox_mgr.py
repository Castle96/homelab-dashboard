"""Proxmox VE REST API client for monitoring and controlling hypervisor nodes, VMs, and LXCs."""

from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .config import Store

_PVE_SSL = ssl.create_default_context()
_PVE_SSL.check_hostname = False
_PVE_SSL.verify_mode = ssl.CERT_NONE


def _human_bytes(num: float) -> str:
    n = float(num or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} TB"


class ProxmoxManager:
    """Communicates with Proxmox VE API using an API token (`PVEAPIToken=USER@REALM!TOKEN=SECRET`)."""

    def __init__(self, store: Store) -> None:
        self.store = store

    def get_config(self, device_id: str) -> dict[str, Any]:
        node_cfg = self.store.get_node_config(device_id)
        return {
            "host": node_cfg.get("pve_host", ""),
            "port": int(node_cfg.get("pve_port", 8006) or 8006),
            "token_id": node_cfg.get("pve_token_id", ""),
            "has_secret": bool(node_cfg.get("pve_token_secret")),
            "node_name": node_cfg.get("pve_node", ""),
        }

    def _build_auth(self, device: dict[str, Any]) -> tuple[str, str]:
        node_cfg = self.store.get_node_config(device["id"])
        token_id = str(node_cfg.get("pve_token_id") or "").strip()
        secret = str(node_cfg.get("pve_token_secret") or "").strip()
        if not token_id or not secret:
            raise RuntimeError("Proxmox API token is not configured for this node.")
        host = str(node_cfg.get("pve_host") or device.get("dns_name") or device.get("ip")).strip()
        port = int(node_cfg.get("pve_port") or 8006)
        base_url = f"https://{host}:{port}/api2/json"
        header = f"PVEAPIToken={token_id}={secret}"
        return base_url, header

    def _request(self, device: dict[str, Any], path: str, method: str = "GET", data: dict[str, Any] | None = None, timeout: int = 12) -> Any:
        base_url, auth_header = self._build_auth(device)
        url = f"{base_url}{path}"
        body_bytes = urllib.parse.urlencode(data).encode("utf-8") if data else None
        req = urllib.request.Request(url, data=body_bytes, method=method)
        req.add_header("Authorization", auth_header)
        if body_bytes is not None:
            req.add_header("Content-Type", "application/x-www-form-urlencoded")
        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=_PVE_SSL))
        try:
            with opener.open(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                return payload.get("data")
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                pass
            raise RuntimeError(f"Proxmox HTTP {e.code}: {detail or e.reason}") from e

    def save_credentials(
        self,
        device_id: str,
        token_id: str,
        token_secret: str,
        port: int = 8006,
        node_name: str = "",
    ) -> dict[str, Any]:
        patch: dict[str, Any] = {
            "pve_enabled": True,
            "pve_token_id": token_id.strip(),
            "pve_port": int(port or 8006),
        }
        if token_secret.strip():
            patch["pve_token_secret"] = token_secret.strip()
        if node_name.strip():
            patch["pve_node"] = node_name.strip()
        self.store.set_node_config(device_id, patch)
        return self.get_config(device_id)

    def get_overview(self, device: dict[str, Any]) -> dict[str, Any]:
        try:
            version = self._request(device, "/version") or {}
            nodes = self._request(device, "/nodes") or []
            resources = self._request(device, "/cluster/resources") or []
        except Exception as exc:
            return {"ok": False, "error": str(exc), "pve_configured": self.get_config(device["id"])["has_secret"]}

        primary = nodes[0] if nodes else {}
        node_name = str(primary.get("node") or "")
        mem_used = int(primary.get("mem") or 0)
        mem_total = int(primary.get("maxmem") or 0)
        disk_used = int(primary.get("disk") or 0)
        disk_total = int(primary.get("maxdisk") or 0)
        cpu_pct = round(float(primary.get("cpu") or 0) * 100, 1)

        guests: list[dict[str, Any]] = []
        for r in resources:
            rtype = str(r.get("type") or "")
            if rtype not in ("qemu", "lxc"):
                continue
            g_mem = int(r.get("mem") or 0)
            g_maxmem = int(r.get("maxmem") or 0)
            guests.append({
                "vmid": int(r.get("vmid") or 0),
                "name": str(r.get("name") or f"{rtype}-{r.get('vmid')}"),
                "type": rtype,
                "node": str(r.get("node") or node_name),
                "status": str(r.get("status") or "unknown"),
                "cpu_pct": round(float(r.get("cpu") or 0) * 100, 1),
                "cpus": r.get("maxcpu") or 1,
                "mem_used": g_mem,
                "mem_total": g_maxmem,
                "mem_label": f"{_human_bytes(g_mem)} / {_human_bytes(g_maxmem)}",
                "uptime_seconds": int(r.get("uptime") or 0),
                "template": bool(r.get("template", 0)),
            })
        guests.sort(key=lambda g: (0 if g["status"] == "running" else 1, g["vmid"]))

        return {
            "ok": True,
            "version": version.get("version", ""),
            "release": version.get("release", ""),
            "nodes": [
                {
                    "node": n.get("node"),
                    "status": n.get("status"),
                    "cpu_pct": round(float(n.get("cpu") or 0) * 100, 1),
                    "maxcpu": n.get("maxcpu"),
                    "mem_used": int(n.get("mem") or 0),
                    "mem_total": int(n.get("maxmem") or 0),
                    "mem_pct": round((int(n.get("mem") or 0) / max(1, int(n.get("maxmem") or 1))) * 100, 1),
                    "mem_label": f"{_human_bytes(n.get('mem', 0))} / {_human_bytes(n.get('maxmem', 0))}",
                    "disk_pct": round((int(n.get("disk") or 0) / max(1, int(n.get("maxdisk") or 1))) * 100, 1),
                    "disk_label": f"{_human_bytes(n.get('disk', 0))} / {_human_bytes(n.get('maxdisk', 0))}",
                    "uptime_seconds": int(n.get("uptime") or 0),
                }
                for n in nodes
            ],
            "primary_node": {
                "node": node_name,
                "cpu_pct": cpu_pct,
                "maxcpu": primary.get("maxcpu") or 1,
                "mem_pct": round((mem_used / max(1, mem_total)) * 100, 1) if mem_total else 0.0,
                "mem_label": f"{_human_bytes(mem_used)} / {_human_bytes(mem_total)}",
                "disk_pct": round((disk_used / max(1, disk_total)) * 100, 1) if disk_total else 0.0,
                "disk_label": f"{_human_bytes(disk_used)} / {_human_bytes(disk_total)}",
                "uptime_seconds": int(primary.get("uptime") or 0),
            },
            "guests": guests,
        }

    def guest_action(self, device: dict[str, Any], node_name: str, guest_type: str, vmid: int, action: str) -> dict[str, Any]:
        if guest_type not in ("qemu", "lxc"):
            return {"ok": False, "error": "Invalid guest type"}
        if action not in ("start", "stop", "shutdown", "reboot", "reset"):
            return {"ok": False, "error": f"Unsupported action: {action}"}
        try:
            upid = self._request(device, f"/nodes/{urllib.parse.quote(node_name)}/{guest_type}/{int(vmid)}/status/{action}", method="POST")
            return {"ok": True, "upid": upid}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def list_snapshots(self, device: dict[str, Any], node_name: str, guest_type: str, vmid: int) -> dict[str, Any]:
        if guest_type not in ("qemu", "lxc"):
            return {"ok": False, "error": "Invalid guest type", "snapshots": []}
        try:
            raw = self._request(device, f"/nodes/{urllib.parse.quote(node_name)}/{guest_type}/{int(vmid)}/snapshot") or []
            snaps = [
                {
                    "name": s.get("name"),
                    "description": s.get("description", ""),
                    "snaptime": s.get("snaptime"),
                    "parent": s.get("parent", ""),
                    "vmstate": bool(s.get("vmstate", 0)),
                }
                for s in raw
                if s.get("name") != "current"
            ]
            snaps.sort(key=lambda x: int(x.get("snaptime") or 0), reverse=True)
            return {"ok": True, "snapshots": snaps}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "snapshots": []}

    def create_snapshot(
        self,
        device: dict[str, Any],
        node_name: str,
        guest_type: str,
        vmid: int,
        snapname: str,
        description: str = "",
    ) -> dict[str, Any]:
        if guest_type not in ("qemu", "lxc"):
            return {"ok": False, "error": "Invalid guest type"}
        import re
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9_\-]{0,39}$", snapname or ""):
            return {"ok": False, "error": "Snapshot name must start with a letter (letters, digits, - or _)"}
        try:
            upid = self._request(
                device,
                f"/nodes/{urllib.parse.quote(node_name)}/{guest_type}/{int(vmid)}/snapshot",
                method="POST",
                data={"snapname": snapname, "description": description[:120]},
            )
            return {"ok": True, "snapname": snapname, "upid": upid}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def rollback_snapshot(self, device: dict[str, Any], node_name: str, guest_type: str, vmid: int, snapname: str) -> dict[str, Any]:
        if guest_type not in ("qemu", "lxc"):
            return {"ok": False, "error": "Invalid guest type"}
        try:
            upid = self._request(
                device,
                f"/nodes/{urllib.parse.quote(node_name)}/{guest_type}/{int(vmid)}/snapshot/{urllib.parse.quote(snapname)}/rollback",
                method="POST",
            )
            return {"ok": True, "upid": upid}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def delete_snapshot(self, device: dict[str, Any], node_name: str, guest_type: str, vmid: int, snapname: str) -> dict[str, Any]:
        if guest_type not in ("qemu", "lxc"):
            return {"ok": False, "error": "Invalid guest type"}
        try:
            upid = self._request(
                device,
                f"/nodes/{urllib.parse.quote(node_name)}/{guest_type}/{int(vmid)}/snapshot/{urllib.parse.quote(snapname)}",
                method="DELETE",
            )
            return {"ok": True, "upid": upid}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def list_storages(self, device: dict[str, Any], node_name: str) -> dict[str, Any]:
        try:
            raw = self._request(device, f"/nodes/{urllib.parse.quote(node_name)}/storage") or []
            backup_stores = [
                {
                    "storage": s.get("storage"),
                    "type": s.get("type"),
                    "content": s.get("content", ""),
                    "avail_label": _human_bytes(s.get("avail", 0)),
                    "total_label": _human_bytes(s.get("total", 0)),
                }
                for s in raw
                if "backup" in str(s.get("content", ""))
            ]
            return {"ok": True, "storages": backup_stores}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "storages": []}

    def start_backup(self, device: dict[str, Any], node_name: str, vmid: int, storage: str = "local") -> dict[str, Any]:
        try:
            upid = self._request(
                device,
                f"/nodes/{urllib.parse.quote(node_name)}/vzdump",
                method="POST",
                data={
                    "vmid": str(int(vmid)),
                    "storage": storage,
                    "mode": "snapshot",
                    "compress": "zstd",
                },
            )
            return {"ok": True, "upid": upid}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
