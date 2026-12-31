"""Declarative service catalog backed by services.toml.

The TOML file is the source of truth. This manager reads it, lets the UI
write it, matches declared services against discovered apps, and reports drift.
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

try:  # Python 3.11+
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]

from .config import BASE_DIR, Store

SERVICES_PATH = BASE_DIR / "services.toml"

SERVICE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,48}$")
URL_RE = re.compile(r"^https?://", re.IGNORECASE)
CRITICALITY_VALUES = ("low", "medium", "high")
DUMP_ORDER = (
    "id", "name", "url", "host", "port", "category", "container",
    "owner", "criticality", "maintenance", "tags", "notes",
)


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        # JSON strings are valid TOML basic strings.
        return json.dumps(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    raise TypeError(f"Unsupported TOML value type: {type(value).__name__}")


def _clean_service(raw: Any) -> tuple[dict[str, Any] | None, list[str]]:
    """Validate and normalise one service entry. Returns (service, errors)."""
    errs: list[str] = []
    if not isinstance(raw, dict):
        return None, ["Each service must be a table ([[services]])."]

    sid = str(raw.get("id") or "").strip().lower()
    if not sid:
        errs.append("Missing 'id'.")
    elif not SERVICE_ID_RE.match(sid):
        errs.append(f"Invalid id '{sid}': use lowercase letters, digits, '-' or '_' (max 49 chars).")

    name = str(raw.get("name") or sid).strip()[:120]
    if not name:
        errs.append("Missing 'name'.")

    url = str(raw.get("url") or "").strip()
    if url and (not URL_RE.match(url) or len(url) > 500):
        errs.append("url must start with http:// or https:// and be under 500 chars.")

    host = str(raw.get("host") or "").strip()[:200]

    port_val = raw.get("port")
    port: int | None = None
    if port_val not in (None, ""):
        if isinstance(port_val, bool) or not isinstance(port_val, int) or not (1 <= port_val <= 65535):
            errs.append("port must be a whole number from 1 to 65535.")
        else:
            port = int(port_val)

    category = str(raw.get("category") or "").strip()[:60]
    container = str(raw.get("container") or "").strip()[:120]
    owner = str(raw.get("owner") or "").strip()[:80]

    criticality = str(raw.get("criticality") or "medium").strip().lower()
    if criticality not in CRITICALITY_VALUES:
        errs.append("criticality must be low, medium or high.")

    notes = str(raw.get("notes") or "").strip()[:1000]
    maintenance = bool(raw.get("maintenance", False))

    raw_tags = raw.get("tags") or []
    if isinstance(raw_tags, str):
        raw_tags = raw_tags.split(",")
    tags: list[str] = []
    if isinstance(raw_tags, (list, tuple)):
        for t in raw_tags:
            tag = str(t).strip().lower()[:40]
            if tag and tag not in tags:
                tags.append(tag)
    else:
        errs.append("tags must be a list of strings.")

    if errs:
        return None, errs

    return {
        "id": sid,
        "name": name,
        "url": url,
        "host": host,
        "port": port,
        "category": category,
        "container": container,
        "owner": owner,
        "criticality": criticality,
        "maintenance": maintenance,
        "tags": tags[:20],
        "notes": notes,
    }, []


class CatalogManager:
    """Reads and writes services.toml and reconciles it with discovery."""

    def __init__(self, store: Store, publish: Callable[[str, dict[str, Any]], None],
                 path: Path | None = None) -> None:
        self.store = store
        self.publish = publish
        self.path = Path(path or SERVICES_PATH)
        self._lock = threading.RLock()
        self._stamp: tuple[int, int] | None = None
        self._cache: dict[str, Any] = {"ok": True, "services": [], "errors": [], "missing_file": False}

    # --- File handling ---

    def _file_stamp(self) -> tuple[int, int] | None:
        try:
            st = self.path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _load(self, force: bool = False) -> dict[str, Any]:
        with self._lock:
            if tomllib is None:
                return {"ok": False, "services": [], "errors": ["Python 3.11+ is required to read TOML."], "missing_file": False}
            stamp = self._file_stamp()
            if not force and stamp == self._stamp:
                return self._cache
            if stamp is None:
                self._stamp = None
                self._cache = {"ok": True, "services": [], "errors": [], "missing_file": True}
                return self._cache
            try:
                data = tomllib.loads(self.path.read_text(encoding="utf-8"))
            except Exception as exc:
                self._stamp = stamp
                self._cache = {"ok": False, "services": [], "errors": [f"TOML parse error: {exc}"], "missing_file": False}
                return self._cache

            raw_list = data.get("services") or []
            errors: list[str] = []
            services: list[dict[str, Any]] = []
            seen: set[str] = set()
            if not isinstance(raw_list, list):
                errors.append("'services' must be an array of tables ([[services]]).")
                raw_list = []
            for idx, raw in enumerate(raw_list, 1):
                svc, errs = _clean_service(raw)
                if errs:
                    errors.extend(f"service #{idx}: {e}" for e in errs)
                    continue
                if svc["id"] in seen:
                    errors.append(f"service #{idx}: duplicate id '{svc['id']}'.")
                    continue
                seen.add(svc["id"])
                services.append(svc)
            self._stamp = stamp
            self._cache = {"ok": True, "services": services, "errors": errors, "missing_file": False}
            return self._cache

    def _dump(self, services: list[dict[str, Any]]) -> str:
        lines = [
            "# Declarative service catalog for Homelab Command.",
            "# Edit this file directly, or use the Catalog page in the dashboard.",
            "# The dashboard shows drift: declared services that are missing, and detected apps that are not declared here.",
            "",
            "version = 1",
            "",
        ]
        for svc in sorted(services, key=lambda s: s["id"]):
            lines.append("[[services]]")
            for key in DUMP_ORDER:
                val = svc.get(key)
                if val is None or val == "" or val == []:
                    continue
                if key == "maintenance" and val is False:
                    continue
                if key == "criticality" and val == "medium":
                    continue
                lines.append(f"{key} = {_toml_value(val)}")
            lines.append("")
        return "\n".join(lines)

    def _save(self, services: list[dict[str, Any]]) -> None:
        text = self._dump(services)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self.path)
        self._stamp = self._file_stamp()
        self._cache = {
            "ok": True,
            "services": sorted(services, key=lambda s: s["id"]),
            "errors": [],
            "missing_file": False,
        }

    # --- Public operations ---

    def list_services(self) -> dict[str, Any]:
        with self._lock:
            data = dict(self._load())
            data["path"] = str(self.path)
            try:
                data["mtime"] = self.path.stat().st_mtime
            except OSError:
                data["mtime"] = 0
            return data

    def reload(self) -> dict[str, Any]:
        with self._lock:
            self._load(force=True)
        return self.list_services()

    def upsert(self, raw: dict[str, Any]) -> dict[str, Any]:
        svc, errs = _clean_service(raw)
        if errs or svc is None:
            return {"ok": False, "error": "; ".join(errs) or "Invalid service"}
        with self._lock:
            cur = list(self._load(force=True).get("services") or [])
            replaced = False
            for i, existing in enumerate(cur):
                if existing["id"] == svc["id"]:
                    cur[i] = svc
                    replaced = True
                    break
            if not replaced:
                cur.append(svc)
            try:
                self._save(cur)
            except Exception as exc:
                return {"ok": False, "error": f"Could not write {self.path}: {exc}"}
        return {"ok": True, "service": svc, "replaced": replaced}

    def delete(self, sid: str) -> dict[str, Any]:
        sid = str(sid or "").strip().lower()
        if not sid:
            return {"ok": False, "error": "Service id is required."}
        with self._lock:
            cur = list(self._load(force=True).get("services") or [])
            nxt = [s for s in cur if s["id"] != sid]
            if len(nxt) == len(cur):
                return {"ok": False, "error": f"Service '{sid}' is not in the catalog."}
            try:
                self._save(nxt)
            except Exception as exc:
                return {"ok": False, "error": f"Could not write {self.path}: {exc}"}
        return {"ok": True, "deleted": sid}

    # --- Reconciliation with discovery ---

    @staticmethod
    def _find_device(dev_map: dict[str, dict[str, Any]], ref: str) -> dict[str, Any] | None:
        ref = (ref or "").strip().lower().rstrip(".")
        if not ref:
            return None
        ref_short = ref.split(".")[0]
        for dev in dev_map.values():
            dns = str(dev.get("dns_name") or "").lower().rstrip(".")
            names = {
                str(dev.get("id") or "").lower(),
                str(dev.get("name") or "").lower(),
                str(dev.get("hostname") or "").lower(),
                str(dev.get("short_name") or "").lower(),
                dns,
                dns.split(".")[0] if dns else "",
                str(dev.get("ip") or "").lower(),
            }
            for ip in dev.get("ips") or []:
                names.add(str(ip).lower())
            names.discard("")
            if ref in names or ref_short in names:
                return dev
        return None

    @staticmethod
    def _app_host_matches(app: dict[str, Any], host: str) -> bool:
        host = (host or "").strip().lower().rstrip(".")
        if not host:
            return False
        host_short = host.split(".")[0]
        dns = str(app.get("dns_name") or "").lower().rstrip(".")
        names = {
            dns,
            dns.split(".")[0] if dns else "",
            str(app.get("device_ip") or "").lower(),
            str(app.get("device_name") or "").lower(),
        }
        names.discard("")
        return host in names or host_short in names

    def _match(
        self,
        svc: dict[str, Any],
        dev_map: dict[str, dict[str, Any]],
        apps: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        host_ref = str(svc.get("host") or "").strip()
        url_parts = urlsplit(svc["url"]) if svc.get("url") else None
        url_host = (url_parts.hostname or "") if url_parts else ""
        url_port: int | None = None
        if url_parts:
            if url_parts.port:
                url_port = url_parts.port
            elif url_parts.scheme == "https":
                url_port = 443
            elif url_parts.scheme == "http":
                url_port = 80
        port = svc.get("port") or url_port
        container = str(svc.get("container") or "").strip().lower()

        ref = host_ref or url_host
        dev = self._find_device(dev_map, ref) if ref else None

        candidates = [a for a in apps if not a.get("hidden")]
        if dev is not None:
            candidates = [a for a in candidates if a.get("device_id") == dev.get("id")]
        elif host_ref:
            # A host was named but it is not a known tailnet device.
            dev = None
            candidates = []
        elif url_host:
            candidates = [a for a in candidates if self._app_host_matches(a, url_host)]

        if container and candidates:
            by_container = [a for a in candidates if str(a.get("container_name") or "").lower() == container]
            if by_container:
                candidates = by_container
        if port and candidates:
            candidates = [a for a in candidates if int(a.get("port") or 0) == int(port)]

        app: dict[str, Any] | None = None
        if candidates:
            app = next((a for a in candidates if a.get("healthy")), candidates[0])

        status = "missing"
        reason = ""
        if app is not None:
            if dev is not None and not dev.get("online"):
                status = "missing"
                reason = f"Host '{dev.get('name')}' is offline."
            elif app.get("healthy"):
                status = "online"
            else:
                status = "down"
                reason = "Service matched but is not healthy."
        else:
            if dev is not None and not dev.get("online"):
                reason = f"Host '{dev.get('name')}' is offline."
            elif dev is not None:
                reason = f"Not detected on host '{dev.get('name')}'."
            elif host_ref:
                reason = f"Host '{host_ref}' is not in the tailnet."
            elif url_host:
                reason = f"No detected service matches {url_host}."
            else:
                reason = "No matching service detected."

        if svc.get("maintenance") and status == "online":
            reason = "In maintenance window."

        out = dict(svc)
        out["_status"] = status
        out["_reason"] = reason
        out["_matched"] = None
        if app is not None:
            out["_matched"] = {
                "key": app.get("key", ""),
                "device_id": app.get("device_id", ""),
                "device_name": app.get("device_name", ""),
                "device_online": bool(app.get("device_online", (dev or {}).get("online", True))),
                "port": app.get("port"),
                "url": app.get("url", ""),
                "healthy": bool(app.get("healthy")),
                "latency_ms": app.get("latency_ms"),
                "status": app.get("status"),
                "title": app.get("title", ""),
                "container_name": app.get("container_name", ""),
                "category": app.get("category", ""),
            }
        return out, app

    def get_catalog(self, devices: Any, apps: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        data = self.list_services()
        dev_map: dict[str, dict[str, Any]] = {}
        if isinstance(devices, dict):
            dev_map = {str(k): v for k, v in devices.items() if isinstance(v, dict)}
        elif isinstance(devices, list):
            dev_map = {str(d.get("id")): d for d in devices if isinstance(d, dict)}
        apps = [a for a in (apps or []) if isinstance(a, dict)]

        matched_keys: set[str] = set()
        out_services: list[dict[str, Any]] = []
        for svc in data.get("services") or []:
            enriched, app = self._match(svc, dev_map, apps)
            if app is not None and app.get("key"):
                matched_keys.add(app["key"])
            out_services.append(enriched)

        undeclared: list[dict[str, Any]] = []
        for app in apps:
            if app.get("hidden"):
                continue
            key = app.get("key")
            if key in matched_keys:
                continue
            undeclared.append({
                "key": key,
                "name": app.get("name", ""),
                "device_id": app.get("device_id", ""),
                "device_name": app.get("device_name", ""),
                "dns_name": app.get("dns_name", ""),
                "port": app.get("port"),
                "url": app.get("url", ""),
                "category": app.get("category", ""),
                "container_name": app.get("container_name", ""),
                "healthy": bool(app.get("healthy")),
            })

        counts = {
            "declared": len(out_services),
            "online": sum(1 for s in out_services if s["_status"] == "online"),
            "down": sum(1 for s in out_services if s["_status"] == "down"),
            "missing": sum(1 for s in out_services if s["_status"] == "missing"),
            "undeclared": len(undeclared),
        }
        return {
            "ok": data.get("ok", True),
            "path": data.get("path", str(self.path)),
            "errors": data.get("errors", []),
            "mtime": data.get("mtime", 0),
            "services": out_services,
            "drift": {
                "missing": [s for s in out_services if s["_status"] == "missing"],
                "undeclared": undeclared,
            },
            "counts": counts,
        }
