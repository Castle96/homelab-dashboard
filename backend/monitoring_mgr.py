"""Monitoring, alerting, and update notifications."""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from typing import Any, Callable

from .config import Store


class MonitoringManager:
    """Evaluates fleet state and emits actionable notifications (with optional webhook)."""

    def __init__(self, store: Store, publish: Callable[[str, dict[str, Any]], None]) -> None:
        self.store = store
        self.publish = publish
        self._lock = threading.RLock()
        # key -> last emitted ts
        self._last_emit: dict[str, float] = {}

    def _cfg(self) -> dict[str, Any]:
        return (self.store.get_config().get("monitoring") or {})

    def _enabled(self) -> bool:
        return bool(self._cfg().get("enabled", True))

    def _cooldown_s(self) -> int:
        try:
            mins = int(self._cfg().get("cooldown_minutes", 60))
        except Exception:
            mins = 60
        return max(0, mins) * 60

    def _should_emit(self, key: str, force: bool = False) -> bool:
        if force:
            return True
        now = time.time()
        cd = self._cooldown_s()
        with self._lock:
            last = self._last_emit.get(key, 0)
            if cd and (now - last) < cd:
                return False
            self._last_emit[key] = now
            return True

    def _post_webhook(self, notif: dict[str, Any]) -> None:
        cfg = self._cfg()
        url = str(cfg.get("webhook_url") or "").strip()
        if not cfg.get("webhook_enabled") or not url:
            return
        payload = {
            "text": f"[{notif.get('severity','info').upper()}] {notif.get('title')}: {notif.get('message')}",
            "notification": notif,
        }
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json", "User-Agent": "HomelabDashboard/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=6) as resp:
                resp.read(256)
        except Exception:
            # Never fail the dashboard because a webhook endpoint is unavailable
            pass

    def notify(self, *, key: str, title: str, message: str, severity: str = "info",
               category: str = "monitoring", meta: dict[str, Any] | None = None,
               actionable: bool = False, action: dict[str, Any] | None = None,
               force: bool = False) -> dict[str, Any] | None:
        if not self._enabled():
            return None
        if not self._should_emit(key, force=force):
            return None
        notif = {
            "key": key,
            "title": title,
            "message": message,
            "severity": severity,  # info|warning|error|success
            "category": category,
            "meta": meta or {},
            "actionable": actionable,
            "action": action or {},
        }
        record = self.store.add_notification(notif)
        # Mirror into event feed too
        ev = self.store.add_event(severity if severity in ("info", "warning", "error", "success") else "info", category, f"{title}: {message}", meta or {})
        self.publish("event", ev)
        self.publish("notification", record)
        # Webhook is best-effort and off-thread to avoid slowing scans
        threading.Thread(target=self._post_webhook, args=(record,), daemon=True).start()
        return record

    # --- State evaluation helpers ---

    def on_snapshot(self, prev_devices: dict[str, dict[str, Any]], new_devices: dict[str, dict[str, Any]]) -> None:
        cfg = self._cfg()
        if not self._enabled():
            return
        # device state changes
        for dev_id, dev in new_devices.items():
            prev = prev_devices.get(dev_id)
            if not prev:
                continue
            if cfg.get("notify_on_offline", True) and prev.get("online") and not dev.get("online"):
                self.notify(
                    key=f"dev-offline:{dev_id}",
                    title="Device offline",
                    message=f"{dev.get('name','device')} is unreachable on the tailnet.",
                    severity="warning",
                    category="tailnet",
                    meta={"device_id": dev_id, "ip": dev.get("ip")},
                )
            if cfg.get("notify_on_online", False) and (not prev.get("online")) and dev.get("online"):
                self.notify(
                    key=f"dev-online:{dev_id}",
                    title="Device online",
                    message=f"{dev.get('name','device')} is back online.",
                    severity="success",
                    category="tailnet",
                    meta={"device_id": dev_id, "ip": dev.get("ip")},
                )

    def on_app_changes(
        self,
        added: list[dict[str, Any]],
        removed: list[dict[str, Any]],
        new_devices: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        cfg = self._cfg()
        if not self._enabled():
            return
        if cfg.get("notify_on_app_down", True):
            if new_devices is not None:
                # Offline hosts already produce a device-offline alert; don't spam one per app too.
                down = [
                    a for a in removed
                    if (new_devices.get(a.get("device_id")) or {}).get("online", True)
                ]
            else:
                down = removed
            shown = down[:3]
            for a in shown:
                self.notify(
                    key=f"app-down:{a.get('key')}",
                    title="App/service down",
                    message=f"{a.get('name')} on {a.get('device_name')}:{a.get('port')} is no longer detected.",
                    severity="warning",
                    category="discovery",
                    meta={"app_key": a.get("key"), "device_id": a.get("device_id"), "port": a.get("port")},
                )
            if len(down) > len(shown):
                hosts = sorted({str(a.get("device_name") or "") for a in down[len(shown):]})
                self.notify(
                    key="app-down-batch",
                    title="Multiple services down",
                    message=f"{len(down) - len(shown)} additional services stopped responding on {', '.join(hosts) or 'the fleet'}.",
                    severity="warning",
                    category="discovery",
                    meta={"count": len(down) - len(shown), "hosts": hosts},
                )
        if cfg.get("notify_on_app_up", False):
            for a in added[:3]:
                self.notify(
                    key=f"app-up:{a.get('key')}",
                    title="App/service detected",
                    message=f"{a.get('name')} is reachable on {a.get('device_name')}:{a.get('port')}.",
                    severity="success",
                    category="discovery",
                    meta={"app_key": a.get("key"), "device_id": a.get("device_id"), "port": a.get("port")},
                )
            if len(added) > 3:
                self.notify(
                    key="app-up-batch",
                    title="Multiple services detected",
                    message=f"{len(added) - 3} additional services came back online.",
                    severity="success",
                    category="discovery",
                    meta={"count": len(added) - 3},
                )

    def notify_update_available(self, device: dict[str, Any], count: int, output: str = "") -> None:
        cfg = self._cfg()
        if not self._enabled() or not cfg.get("notify_on_updates", True):
            return
        if count <= 0:
            return
        self.notify(
            key=f"updates:{device.get('id')}:{count}",
            title="Updates available",
            message=f"{device.get('name')} has {count} package update(s) available. Open Updates to review/install.",
            severity="warning",
            category="updates",
            meta={"device_id": device.get("id"), "count": count, "sample": output[:800]},
            actionable=True,
            action={"type": "open_updates", "device_id": device.get("id")},
        )
