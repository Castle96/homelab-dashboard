"""Thread-safe JSON configuration and state store."""

from __future__ import annotations

import json
import os
import threading
import time
from copy import deepcopy
from pathlib import Path
from typing import Any

__all__ = ["BASE_DIR", "DATA_DIR", "UPLOADS_DIR", "CONFIG_PATH", "HISTORY_PATH", "EVENTS_PATH", "NOTIFICATIONS_PATH",
           "DEFAULT_SCAN_PORTS", "DEFAULT_CONFIG", "_deep_merge", "Store"]

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
UPLOADS_DIR = BASE_DIR / "uploads"
CONFIG_PATH = DATA_DIR / "config.json"
HISTORY_PATH = DATA_DIR / "transfers.json"
EVENTS_PATH = DATA_DIR / "events.json"
NOTIFICATIONS_PATH = DATA_DIR / "notifications.json"

DEFAULT_SCAN_PORTS = [
    22, 53, 80, 81, 111, 443, 445, 631, 1883, 2049, 2222, 2283,
    2375, 2376, 3000, 3001, 3002, 3128, 3306, 4000, 4533, 5000,
    5001, 5055, 5230, 5252, 5432, 5678, 6379, 6767, 7575, 7878, 8000,
    8006, 8007, 8080, 8081, 8082, 8086, 8088, 8090, 8096, 8123,
    8181, 8200, 8384, 8443, 8686, 8888, 8989, 9000, 9001, 9090,
    9091, 9100, 9443, 9696, 10000, 11434, 13378, 19999, 32400,
]

DEFAULT_CONFIG: dict[str, Any] = {
    "owner_email": "kcastle96@gmail.com",
    "exclude_os": ["ios"],
    "exclude_patterns": ["iphone"],
    "tailnet_poll_seconds": 25,
    "port_scan_seconds": 60,
    "podman_poll_seconds": 30,
    "scan_ports": DEFAULT_SCAN_PORTS,
    "custom_ports_by_host": {},
    "custom_watches": [],
    "app_overrides": {},
    "nodes": {},
    "ssh": {
        "default_user": "kyle",
        "default_port": 22,
        "key_path": str(DATA_DIR / "keys" / "homelab_ed25519"),
        "use_sudo_podman": False,
    },
    "file_push": {
        "default_dest": "~/incoming",
        "max_upload_mb": 256,
    },
    "ui": {
        "show_offline_devices": True,
        "device_filter": "all",
        "pinned_devices": [],
    },
    "monitoring": {
        "enabled": True,
        "notify_on_updates": True,
        "notify_on_offline": True,
        "notify_on_online": False,
        "notify_on_app_down": True,
        "notify_on_app_up": False,
        "cooldown_minutes": 60,
        "webhook_url": "",
        "webhook_enabled": False,
    },
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


class Store:
    """Thread-safe JSON-backed persistence for config, events, and transfers."""

    def __init__(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.config: dict[str, Any] = self._load_json(CONFIG_PATH, DEFAULT_CONFIG, merge_defaults=True)
        self.transfers: list[dict[str, Any]] = self._load_json(HISTORY_PATH, [])
        self.events: list[dict[str, Any]] = self._load_json(EVENTS_PATH, [])
        self.notifications: list[dict[str, Any]] = self._load_json(NOTIFICATIONS_PATH, [])
        if not CONFIG_PATH.exists():
            self._save_json(CONFIG_PATH, self.config)

    @staticmethod
    def _load_json(path: Path, default: Any, merge_defaults: bool = False) -> Any:
        if not path.exists():
            return deepcopy(default)
        try:
            with path.open("r", encoding="utf-8") as f:
                data = json.load(f)
            if merge_defaults and isinstance(default, dict) and isinstance(data, dict):
                return _deep_merge(default, data)
            return data
        except Exception:
            return deepcopy(default)

    @staticmethod
    def _save_json(path: Path, data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=False)
        os.replace(tmp, path)

    def get_config(self) -> dict[str, Any]:
        with self._lock:
            return deepcopy(self.config)

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self.config = _deep_merge(self.config, patch)
            self._save_json(CONFIG_PATH, self.config)
            return deepcopy(self.config)

    def set_node_config(self, host_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            nodes = self.config.setdefault("nodes", {})
            cur = nodes.get(host_id, {})
            if not isinstance(cur, dict):
                cur = {}
            cur.update(patch)
            nodes[host_id] = cur
            self._save_json(CONFIG_PATH, self.config)
            return deepcopy(cur)

    def get_node_config(self, host_id: str) -> dict[str, Any]:
        with self._lock:
            return deepcopy(self.config.get("nodes", {}).get(host_id, {}))

    def set_app_override(self, key: str, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            overrides = self.config.setdefault("app_overrides", {})
            cur = overrides.get(key, {})
            cur.update(patch)
            overrides[key] = cur
            self._save_json(CONFIG_PATH, self.config)
            return deepcopy(cur)

    def add_transfer(self, record: dict[str, Any]) -> None:
        with self._lock:
            self.transfers.insert(0, record)
            self.transfers = self.transfers[:200]
            self._save_json(HISTORY_PATH, self.transfers)

    def get_transfers(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            return deepcopy(self.transfers[:limit])

    def add_event(self, level: str, category: str, message: str, meta: dict[str, Any] | None = None) -> dict[str, Any]:
        event = {
            "id": f"evt-{int(time.time() * 1000)}-{len(self.events)}",
            "ts": time.time(),
            "level": level,
            "category": category,
            "message": message,
            "meta": meta or {},
        }
        with self._lock:
            self.events.insert(0, event)
            self.events = self.events[:300]
            self._save_json(EVENTS_PATH, self.events)
        return event

    def get_events(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            return deepcopy(self.events[:limit])

    # --- Notifications / Alerts ---

    def add_notification(self, notif: dict[str, Any]) -> dict[str, Any]:
        record = {
            "id": f"ntf-{int(time.time() * 1000)}-{len(self.notifications)}",
            "ts": time.time(),
            "read": False,
            **notif,
        }
        with self._lock:
            self.notifications.insert(0, record)
            self.notifications = self.notifications[:400]
            self._save_json(NOTIFICATIONS_PATH, self.notifications)
        return record

    def get_notifications(self, limit: int = 120, unread_only: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            items = [n for n in self.notifications if (not unread_only or not n.get("read"))]
            return deepcopy(items[:limit])

    def mark_notifications_read(self, ids: list[str] | None = None, all_read: bool = False) -> int:
        changed = 0
        with self._lock:
            wanted = set(ids or [])
            for n in self.notifications:
                if all_read or n.get("id") in wanted:
                    if not n.get("read"):
                        n["read"] = True
                        n["read_at"] = time.time()
                        changed += 1
            if changed:
                self._save_json(NOTIFICATIONS_PATH, self.notifications)
        return changed

    def clear_notifications(self) -> None:
        with self._lock:
            self.notifications = []
            self._save_json(NOTIFICATIONS_PATH, self.notifications)
