"""Home Assistant OS manager via Proxmox QEMU guest agent (plus optional HA API token)."""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .config import Store
from .proxmox_mgr import ProxmoxManager

SAFE_SLUG_RE = re.compile(r"^[a-zA-Z0-9_\-]+$")
ALLOWED_ADDON_ACTIONS = {"start", "stop", "restart", "update"}


class HomeAssistantManager:
    """Manages Home Assistant OS add-ons, updates, and health via `carl` guest agent."""

    def __init__(self, store: Store, proxmox: ProxmoxManager) -> None:
        self.store = store
        self.proxmox = proxmox

    def _find_pve_device(self, all_devices: list[dict[str, Any]]) -> dict[str, Any] | None:
        for d in all_devices:
            if d.get("pve_configured") or d.get("short_name", "").lower() == "carl":
                return d
        return None

    def _get_ha_vm_target(self, all_devices: list[dict[str, Any]]) -> tuple[dict[str, Any], str, int]:
        pve_dev = self._find_pve_device(all_devices)
        if not pve_dev:
            raise RuntimeError("Proxmox host (carl) not found in tailnet.")
        node_cfg = self.store.get_node_config(pve_dev["id"])
        pve_node = str(node_cfg.get("pve_node") or "Carl")
        vmid = int(node_cfg.get("ha_vmid") or 100)
        return pve_dev, pve_node, vmid

    def _qga_exec(self, pve_dev: dict[str, Any], pve_node: str, vmid: int, cmd_str: str, timeout: int = 45) -> dict[str, Any]:
        base_url, auth_header = self.proxmox._build_auth(pve_dev)
        body = urllib.parse.urlencode([
            ("command", "/bin/sh"),
            ("command", "-c"),
            ("command", cmd_str),
        ]).encode("utf-8")
        req = urllib.request.Request(
            f"{base_url}/nodes/{urllib.parse.quote(pve_node)}/qemu/{int(vmid)}/agent/exec",
            data=body,
            method="POST",
            headers={"Authorization": auth_header, "Content-Type": "application/x-www-form-urlencoded"},
        )
        import ssl
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx))
        with opener.open(req, timeout=15) as r:
            pid = json.loads(r.read().decode("utf-8"))["data"]["pid"]

        deadline = time.time() + timeout
        while time.time() < deadline:
            st = self.proxmox._request(
                pve_dev,
                f"/nodes/{urllib.parse.quote(pve_node)}/qemu/{int(vmid)}/agent/exec-status?pid={pid}",
                timeout=12,
            )
            if isinstance(st, dict) and st.get("exited"):
                return st
            time.sleep(0.6)
        return {"exited": 0, "exitcode": -1, "out-data": "", "err-data": "Guest agent command timed out"}

    def get_overview(self, all_devices: list[dict[str, Any]]) -> dict[str, Any]:
        try:
            pve_dev, pve_node, vmid = self._get_ha_vm_target(all_devices)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

        cmd = (
            "echo '===INFO==='; ha info --raw-json 2>/dev/null || echo '{}'; "
            "echo '===CORE==='; ha core info --raw-json 2>/dev/null || echo '{}'; "
            "echo '===OS==='; ha os info --raw-json 2>/dev/null || echo '{}'; "
            "echo '===APPS==='; ha apps --raw-json 2>/dev/null || ha addons --raw-json 2>/dev/null || echo '{}'"
        )
        try:
            res = self._qga_exec(pve_dev, pve_node, vmid, cmd, timeout=25)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

        raw = str(res.get("out-data") or "")
        sections: dict[str, dict[str, Any]] = {}
        cur = None
        buf: list[str] = []
        for line in raw.splitlines():
            if line.startswith("===") and line.endswith("==="):
                if cur and buf:
                    txt = "\n".join(buf).strip()
                    idx = txt.find("{")
                    if idx != -1:
                        try:
                            sections[cur] = json.loads(txt[idx:])
                        except Exception:
                            sections[cur] = {}
                cur = line.strip("=")
                buf = []
            else:
                buf.append(line)
        if cur and buf:
            txt = "\n".join(buf).strip()
            idx = txt.find("{")
            if idx != -1:
                try:
                    sections[cur] = json.loads(txt[idx:])
                except Exception:
                    sections[cur] = {}

        info_d = (sections.get("INFO") or {}).get("data") or {}
        core_d = (sections.get("CORE") or {}).get("data") or {}
        os_d = (sections.get("OS") or {}).get("data") or {}
        apps_raw = (sections.get("APPS") or {}).get("data") or {}
        addons = apps_raw.get("addons") or apps_raw.get("apps") or []

        return {
            "ok": True,
            "vmid": vmid,
            "pve_node": pve_node,
            "info": {
                "hostname": info_d.get("hostname", "homeassistant"),
                "os": info_d.get("operating_system", ""),
                "supervisor": info_d.get("supervisor", ""),
                "homeassistant": info_d.get("homeassistant", ""),
                "timezone": info_d.get("timezone", ""),
                "state": info_d.get("state", ""),
                "channel": info_d.get("channel", ""),
            },
            "updates": {
                "core_version": core_d.get("version", ""),
                "core_latest": core_d.get("version_latest", ""),
                "core_update": bool(core_d.get("update_available", False)),
                "os_version": os_d.get("version", ""),
                "os_latest": os_d.get("version_latest", ""),
                "os_update": bool(os_d.get("update_available", False)),
            },
            "addons": [
                {
                    "name": a.get("name", ""),
                    "slug": a.get("slug", ""),
                    "description": a.get("description", ""),
                    "version": a.get("version", ""),
                    "version_latest": a.get("version_latest", ""),
                    "update_available": bool(a.get("update_available", False)),
                    "state": a.get("state", "unknown"),
                }
                for a in addons
            ],
        }

    def addon_action(self, all_devices: list[dict[str, Any]], slug: str, action: str) -> dict[str, Any]:
        if not SAFE_SLUG_RE.match(slug):
            return {"ok": False, "error": "Invalid add-on slug"}
        if action not in ALLOWED_ADDON_ACTIONS:
            return {"ok": False, "error": f"Unsupported action: {action}"}
        try:
            pve_dev, pve_node, vmid = self._get_ha_vm_target(all_devices)
            res = self._qga_exec(pve_dev, pve_node, vmid, f"ha apps {action} {slug} 2>&1", timeout=90)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        out = (str(res.get("out-data") or "") + "\n" + str(res.get("err-data") or "")).strip()
        return {"ok": res.get("exitcode") == 0, "output": out or "Done."}

    def addon_logs(self, all_devices: list[dict[str, Any]], slug: str, lines: int = 120) -> dict[str, Any]:
        if not SAFE_SLUG_RE.match(slug):
            return {"ok": False, "error": "Invalid add-on slug"}
        lines = max(20, min(int(lines), 500))
        try:
            pve_dev, pve_node, vmid = self._get_ha_vm_target(all_devices)
            res = self._qga_exec(pve_dev, pve_node, vmid, f"ha apps logs {slug} 2>&1 | tail -n {lines}", timeout=20)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "logs": str(res.get("out-data") or "")}

    def core_action(self, all_devices: list[dict[str, Any]], action: str) -> dict[str, Any]:
        if action not in ("restart", "check", "update"):
            return {"ok": False, "error": f"Unsupported core action: {action}"}
        try:
            pve_dev, pve_node, vmid = self._get_ha_vm_target(all_devices)
            res = self._qga_exec(pve_dev, pve_node, vmid, f"ha core {action} 2>&1", timeout=120)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        out = (str(res.get("out-data") or "") + "\n" + str(res.get("err-data") or "")).strip()
        return {"ok": res.get("exitcode") == 0, "output": out or "Done."}
