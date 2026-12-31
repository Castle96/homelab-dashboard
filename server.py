#!/usr/bin/env python3
"""Homelab Command Dashboard — zero-dependency Python stdlib server with live SSE."""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import queue
import re
import signal
import sys
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from backend.automation_mgr import AutomationManager
from backend.catalog_mgr import CatalogManager
from backend.config import BASE_DIR, Store
from backend.discovery import DiscoveryEngine
from backend.file_push import FilePusher
from backend.ha_mgr import HomeAssistantManager
from backend.life_mgr import LifeManager
from backend.monitoring_mgr import MonitoringManager
from backend.podman_mgr import PodmanManager
from backend.proxmox_mgr import ProxmoxManager
from backend.roman_mgr import RomanManager
from backend.ssh_mgr import SSHManager

STATIC_DIR = BASE_DIR / "static"


class SSEHub:
    """Thread-safe Server-Sent Events broadcaster."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clients: list[queue.Queue[str]] = []

    def subscribe(self) -> queue.Queue[str]:
        q: queue.Queue[str] = queue.Queue(maxsize=64)
        with self._lock:
            self._clients.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[str]) -> None:
        with self._lock:
            if q in self._clients:
                self._clients.remove(q)

    def publish(self, event_name: str, payload: dict[str, Any]) -> None:
        msg = f"event: {event_name}\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n"
        with self._lock:
            dead: list[queue.Queue[str]] = []
            for q in self._clients:
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                self._clients.remove(q)


def parse_multipart(content_type: str, body: bytes) -> tuple[dict[str, list[str]], list[tuple[str, bytes]]]:
    """Minimal, reliable RFC 7578 multipart/form-data parser (Python 3.13+ compatible)."""
    m = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', content_type, re.IGNORECASE)
    if not m:
        raise ValueError("Missing multipart boundary")
    boundary = (m.group(1) or m.group(2)).encode("latin-1")
    delimiter = b"--" + boundary

    fields: dict[str, list[str]] = {}
    files: list[tuple[str, bytes]] = []

    parts = body.split(delimiter)
    for part in parts[1:]:
        if part.startswith(b"--"):
            break
        if part.startswith(b"\r\n"):
            part = part[2:]
        elif part.startswith(b"\n"):
            part = part[1:]
        sep = b"\r\n\r\n"
        idx = part.find(sep)
        trim = 2
        if idx == -1:
            sep = b"\n\n"
            idx = part.find(sep)
            trim = 1
        if idx == -1:
            continue
        raw_headers = part[:idx].decode("utf-8", errors="replace")
        content = part[idx + len(sep):]
        if content.endswith(b"\r\n"):
            content = content[:-2]
        elif content.endswith(b"\n"):
            content = content[:-1]

        disp_line = ""
        for hline in raw_headers.splitlines():
            if hline.lower().startswith("content-disposition:"):
                disp_line = hline
                break
        if not disp_line:
            continue
        name_m = re.search(r'name="([^"]*)"', disp_line)
        if not name_m:
            continue
        field_name = name_m.group(1)
        fn_m = re.search(r'filename="([^"]*)"', disp_line)
        if fn_m:
            filename = fn_m.group(1)
            if filename:
                files.append((filename, content))
        else:
            fields.setdefault(field_name, []).append(content.decode("utf-8", errors="replace"))

    return fields, files


class AppContext:
    def __init__(self, auth_token: str = "") -> None:
        self.auth_token = auth_token
        self.sse = SSEHub()
        self.store = Store()
        self.catalog = CatalogManager(self.store, self.sse.publish)
        self.monitoring = MonitoringManager(self.store, self.sse.publish)
        self.ssh = SSHManager(self.store)
        self.podman = PodmanManager(self.store, self.ssh)
        self.proxmox = ProxmoxManager(self.store)
        self.ha = HomeAssistantManager(self.store, self.proxmox)
        self.pusher = FilePusher(self.store, self.ssh, self.sse.publish)
        self.discovery = DiscoveryEngine(
            self.store,
            self.sse.publish,
            ssh_mgr=self.ssh,
            proxmox_mgr=self.proxmox,
            monitoring=self.monitoring,
        )
        self.automation = AutomationManager(
            self.store,
            self.ssh,
            self.podman,
            self.proxmox,
            self.discovery.get_all_devices,
            self.sse.publish,
            monitoring=self.monitoring,
        )
        self.roman = RomanManager(self.proxmox, self.discovery.get_all_devices)
        self.life = LifeManager()


_SECRET_KEY_HINTS = ("secret", "password", "passwd", "private_key", "api_key", "apikey", "authorization")


def _is_secret_key(key: str) -> bool:
    low = key.lower()
    return low == "token" or low.endswith("_token") or any(h in low for h in _SECRET_KEY_HINTS)


def _redact_value(value: Any) -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, val in value.items():
            if _is_secret_key(str(key)):
                out[key] = "***redacted***" if val else ""
            else:
                out[key] = _redact_value(val)
        return out
    if isinstance(value, list):
        return [_redact_value(v) for v in value]
    return value


def _redact_config(cfg: dict[str, Any]) -> dict[str, Any]:
    nodes = {}
    for nid, ncfg in (cfg.get("nodes") or {}).items():
        if isinstance(ncfg, dict):
            has_secret = bool(ncfg.get("pve_token_secret"))
            clean = {k: v for k, v in ncfg.items() if not _is_secret_key(str(k))}
            clean = _redact_value(clean)
            clean["pve_has_secret"] = has_secret
            nodes[nid] = clean
    out = _redact_value(dict(cfg))
    out["nodes"] = nodes
    return out


def make_handler(ctx: AppContext):
    class DashboardHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            # Keep stdout quiet for noisy polls; print errors/actions explicitly
            if args and str(args[1]).startswith(("4", "5")):
                sys.stderr.write(f"[{self.log_date_time_string()}] {format % args}\n")

        def _check_auth(self, query: dict[str, list[str]]) -> bool:
            if not ctx.auth_token:
                return True
            hdr = self.headers.get("Authorization", "")
            if hdr == f"Bearer {ctx.auth_token}":
                return True
            if query.get("token", [""])[0] == ctx.auth_token:
                return True
            return False

        def _send_json(self, data: Any, status: int = 200) -> None:
            raw = json.dumps(data, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_error_json(self, message: str, status: int = 400) -> None:
            self._send_json({"ok": False, "error": message}, status=status)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            if length > 8 * 1024 * 1024:
                raise ValueError("Payload too large")
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def _serve_static(self, rel_path: str) -> None:
            rel = rel_path.lstrip("/") or "index.html"
            candidate = (STATIC_DIR / rel).resolve()
            try:
                candidate.relative_to(STATIC_DIR.resolve())
            except ValueError:
                self._send_error_json("Forbidden", 403)
                return
            if candidate.is_dir():
                candidate = candidate / "index.html"
            if not candidate.exists() or not candidate.is_file():
                # SPA fallback
                candidate = STATIC_DIR / "index.html"
            mime, _ = mimetypes.guess_type(str(candidate))
            data = candidate.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)

        def _handle_sse(self) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()

            q = ctx.sse.subscribe()
            try:
                # Immediately push current snapshot on connect
                init_snap = ctx.discovery.get_snapshot()
                first_msg = f"event: snapshot\ndata: {json.dumps(init_snap, separators=(',', ':'))}\n\n"
                self.wfile.write(first_msg.encode("utf-8"))
                self.wfile.flush()

                while True:
                    try:
                        msg = q.get(timeout=15)
                        self.wfile.write(msg.encode("utf-8"))
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": heartbeat\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                ctx.sse.unsubscribe(q)

        def _catalog_payload(self) -> dict[str, Any]:
            snap = ctx.discovery.get_snapshot()
            return ctx.catalog.get_catalog(ctx.discovery.get_all_devices(), snap.get("apps") or [])

        def _full_snapshot_response(self) -> dict[str, Any]:
            snap = ctx.discovery.get_snapshot()
            snap["catalog"] = ctx.catalog.get_catalog(ctx.discovery.get_all_devices(), snap.get("apps") or [])
            snap["config"] = _redact_config(ctx.store.get_config())
            snap["ssh_key"] = ctx.ssh.get_key_status()
            snap["events"] = ctx.store.get_events(80)
            snap["transfers"] = ctx.store.get_transfers(40)
            snap["notifications"] = ctx.store.get_notifications(120)
            snap["notification_unread"] = len([n for n in snap["notifications"] if not n.get("read")])
            snap["server_time"] = time.time()
            return snap

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)

            if path == "/roman":
                self._serve_static("/roman.html")
                return
            if path == "/healthz":
                self._send_json(ctx.roman.healthz())
                return
            if not path.startswith("/api/"):
                self._serve_static(path)
                return

            if not self._check_auth(query):
                self._send_error_json("Unauthorized", 401)
                return

            if path in ("/api/roman/status", "/api/status"):
                self._send_json(ctx.roman.api_status())
                return
            if path in ("/api/roman/telemetry/latest", "/api/telemetry/latest"):
                node = query.get("node", [None])[0]
                self._send_json({"ok": True, "telemetry": ctx.roman.telemetry_payload(node=node)})
                return
            if path in ("/api/roman/telemetry/history", "/api/telemetry/history"):
                node = query.get("node", [None])[0]
                limit = max(1, min(int(query.get("limit", ["50"])[0] or 50), 500))
                self._send_json({"ok": True, "node": node, "items": ctx.roman.telemetry_history(node=node, limit=limit)})
                return
            if path == "/api/events":
                self._handle_sse()
                return
            if path == "/api/snapshot":
                self._send_json(self._full_snapshot_response())
                return
            if path == "/api/catalog":
                self._send_json({"ok": True, "catalog": self._catalog_payload()})
                return
            if path == "/api/config":
                self._send_json({"ok": True, "config": _redact_config(ctx.store.get_config())})
                return
            if path == "/api/ssh/key":
                self._send_json({"ok": True, "ssh_key": ctx.ssh.get_key_status()})
                return
            if path == "/api/transfers":
                self._send_json({"ok": True, "transfers": ctx.store.get_transfers(100)})
                return
            if path == "/api/activity":
                self._send_json({"ok": True, "events": ctx.store.get_events(150)})
                return
            if path == "/api/notifications":
                unread_only = query.get("unread", ["0"])[0] in ("1", "true", "yes")
                items = ctx.store.get_notifications(200, unread_only=unread_only)
                unread = len([n for n in ctx.store.get_notifications(400) if not n.get("read")])
                return self._send_json({"ok": True, "notifications": items, "unread": unread})
            if path == "/api/automations":
                self._send_json(ctx.automation.list_data())
                return
            if path == "/api/ha/overview":
                self._send_json(ctx.ha.get_overview(ctx.discovery.get_all_devices()))
                return
            if path == "/api/life":
                uid = query.get("user_id", [None])[0]
                try:
                    uid_int = int(uid) if uid else None
                except ValueError:
                    uid_int = None
                return self._send_json(ctx.life.get_state(user_id=uid_int))

            m = re.match(r"^/api/ha/addons/([^/]+)/logs$", path)
            if m:
                slug = urllib.parse.unquote(m.group(1))
                lines = int(query.get("lines", ["120"])[0])
                return self._send_json(ctx.ha.addon_logs(ctx.discovery.get_all_devices(), slug, lines=lines))

            m = re.match(r"^/api/nodes/([^/]+)/proxmox/snapshots$", path)
            if m:
                dev = ctx.discovery.get_device(urllib.parse.unquote(m.group(1)))
                if not dev:
                    return self._send_error_json("Device not found", 404)
                node_name = query.get("node", ["Carl"])[0]
                gtype = query.get("type", ["qemu"])[0]
                vmid = int(query.get("vmid", ["100"])[0])
                return self._send_json(ctx.proxmox.list_snapshots(dev, node_name, gtype, vmid))

            m = re.match(r"^/api/nodes/([^/]+)/proxmox/storages$", path)
            if m:
                dev = ctx.discovery.get_device(urllib.parse.unquote(m.group(1)))
                if not dev:
                    return self._send_error_json("Device not found", 404)
                node_name = query.get("node", ["Carl"])[0]
                return self._send_json(ctx.proxmox.list_storages(dev, node_name))

            # Node routes
            m = re.match(r"^/api/nodes/([^/]+)/proxmox/overview$", path)
            if m:
                dev = ctx.discovery.get_device(urllib.parse.unquote(m.group(1)))
                if not dev:
                    return self._send_error_json("Device not found", 404)
                res = ctx.proxmox.get_overview(dev)
                res["pve_config"] = ctx.proxmox.get_config(dev["id"])
                return self._send_json(res)

            m = re.match(r"^/api/nodes/([^/]+)/ssh/onboarding$", path)
            if m:
                dev = ctx.discovery.get_device(urllib.parse.unquote(m.group(1)))
                if not dev:
                    return self._send_error_json("Device not found", 404)
                return self._send_json({"ok": True, "onboarding": ctx.ssh.onboarding_commands(dev)})

            m = re.match(r"^/api/nodes/([^/]+)/podman/overview$", path)
            if m:
                dev = ctx.discovery.get_device(urllib.parse.unquote(m.group(1)))
                if not dev:
                    return self._send_error_json("Device not found", 404)
                return self._send_json(ctx.podman.get_host_overview(dev))

            m = re.match(r"^/api/nodes/([^/]+)/podman/containers$", path)
            if m:
                dev = ctx.discovery.get_device(urllib.parse.unquote(m.group(1)))
                if not dev:
                    return self._send_error_json("Device not found", 404)
                return self._send_json(ctx.podman.list_containers(dev))

            m = re.match(r"^/api/nodes/([^/]+)/podman/images$", path)
            if m:
                dev = ctx.discovery.get_device(urllib.parse.unquote(m.group(1)))
                if not dev:
                    return self._send_error_json("Device not found", 404)
                return self._send_json(ctx.podman.list_images(dev))

            m = re.match(r"^/api/nodes/([^/]+)/podman/stats$", path)
            if m:
                dev = ctx.discovery.get_device(urllib.parse.unquote(m.group(1)))
                if not dev:
                    return self._send_error_json("Device not found", 404)
                return self._send_json(ctx.podman.get_stats(dev))

            m = re.match(r"^/api/nodes/([^/]+)/podman/containers/([^/]+)/logs$", path)
            if m:
                dev = ctx.discovery.get_device(urllib.parse.unquote(m.group(1)))
                cid = urllib.parse.unquote(m.group(2))
                if not dev:
                    return self._send_error_json("Device not found", 404)
                tail = int(query.get("tail", ["200"])[0])
                return self._send_json(ctx.podman.container_logs(dev, cid, tail=tail))

            m = re.match(r"^/api/nodes/([^/]+)/podman/containers/([^/]+)/inspect$", path)
            if m:
                dev = ctx.discovery.get_device(urllib.parse.unquote(m.group(1)))
                cid = urllib.parse.unquote(m.group(2))
                if not dev:
                    return self._send_error_json("Device not found", 404)
                return self._send_json(ctx.podman.container_inspect(dev, cid))

            self._send_error_json("Not found", 404)

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)

            if not self._check_auth(query):
                self._send_error_json("Unauthorized", 401)
                return

            if path == "/api/push":
                return self._handle_file_push()

            try:
                body = self._read_json()
            except Exception as exc:
                return self._send_error_json(f"Invalid JSON: {exc}", 400)

            if path in ("/api/roman/telemetry", "/api/telemetry"):
                if not isinstance(body, dict):
                    return self._send_error_json("payload must be a JSON object", 400)
                for key in ("temp_c", "humidity_pct", "dew_point_c", "distance_cm", "level_pct", "ts"):
                    val = body.get(key)
                    if val is not None and val != "":
                        try:
                            float(val)
                        except (TypeError, ValueError):
                            return self._send_error_json(f"{key} must be a number", 400)
                saved = ctx.roman.record_telemetry(body)
                ev = ctx.store.add_event("info", "roman", f"Telemetry from {saved.get('node')}: {saved.get('status')}")
                ctx.sse.publish("event", ev)
                return self._send_json({"ok": True, "telemetry": saved, "progress": ctx.roman.progress()})

            m = re.match(r"^/(?:api/roman/)?quests/([0-9]+)/(complete|uncomplete)$", path)
            if m:
                qid = int(m.group(1))
                action = m.group(2)
                if action == "uncomplete":
                    token = os.getenv("ROMAN_COMMAND_ADMIN_TOKEN")
                    if token and (self.headers.get("x-admin-token") or query.get("token", [""])[0]) != token:
                        return self._send_error_json("unauthorized", 401)
                    changed = ctx.roman.uncomplete_quest(qid)
                else:
                    changed = ctx.roman.complete_quest(qid)
                return self._send_json({"ok": True, "id": qid, "changed": changed, "progress": ctx.roman.progress()})

            if path in ("/api/roman/quests/reset", "/api/quests/reset"):
                token = os.getenv("ROMAN_COMMAND_ADMIN_TOKEN")
                if token and (self.headers.get("x-admin-token") or query.get("token", [""])[0]) != token:
                    return self._send_error_json("unauthorized", 401)
                return self._send_json({"ok": True, "changed": ctx.roman.reset_quests(), "progress": ctx.roman.progress()})

            if path == "/api/scan":
                threading.Thread(target=ctx.discovery.scan_now, kwargs={"full_ports": True}, daemon=True).start()
                return self._send_json({"ok": True, "scanning": True})

            if path == "/api/catalog/services":
                raw = body.get("service") if isinstance(body.get("service"), dict) else body
                res = ctx.catalog.upsert(raw)
                if not res.get("ok"):
                    return self._send_json(res)
                svc = res.get("service") or {}
                action = "updated" if res.get("replaced") else "added"
                ev = ctx.store.add_event("info", "catalog", f"Catalog: {action} service {svc.get('name')} ({svc.get('id')})")
                ctx.sse.publish("event", ev)
                return self._send_json({"ok": True, "service": svc, "replaced": bool(res.get("replaced")), "catalog": self._catalog_payload()})

            if path == "/api/catalog/delete":
                sid = str(body.get("id") or "")
                res = ctx.catalog.delete(sid)
                if not res.get("ok"):
                    return self._send_json(res)
                ev = ctx.store.add_event("info", "catalog", f"Catalog: deleted service {sid.strip().lower()}")
                ctx.sse.publish("event", ev)
                return self._send_json({"ok": True, "deleted": sid.strip().lower(), "catalog": self._catalog_payload()})

            if path == "/api/catalog/reload":
                ctx.catalog.reload()
                return self._send_json({"ok": True, "catalog": self._catalog_payload()})

            if path == "/api/config":
                allowed_keys = {
                    "owner_email", "tailnet_poll_seconds", "port_scan_seconds",
                    "podman_poll_seconds", "scan_ports", "custom_ports_by_host",
                    "ssh", "file_push", "exclude_patterns", "exclude_os",
                    "monitoring", "ui",
                }
                patch = {k: v for k, v in body.items() if k in allowed_keys}
                updated = ctx.store.update_config(patch)
                ctx.discovery.trigger_scan()
                ev = ctx.store.add_event("info", "config", "Dashboard settings updated")
                ctx.sse.publish("event", ev)
                return self._send_json({"ok": True, "config": _redact_config(updated)})

            if path == "/api/apps/override":
                key = str(body.get("key") or "").strip()
                if not key:
                    return self._send_error_json("App key is required", 400)
                patch = {k: body[k] for k in ("name", "category", "url", "hidden") if k in body}
                ov = ctx.store.set_app_override(key, patch)
                ctx.discovery.trigger_scan()
                return self._send_json({"ok": True, "override": ov})

            if path == "/api/ssh/key/generate":
                try:
                    ks = ctx.ssh.generate_key(overwrite=bool(body.get("overwrite", False)))
                    ev = ctx.store.add_event("info", "ssh", "Dashboard Ed25519 SSH key ready")
                    ctx.sse.publish("event", ev)
                    return self._send_json({"ok": True, "ssh_key": ks})
                except Exception as exc:
                    return self._send_error_json(str(exc), 500)

            m = re.match(r"^/api/nodes/([^/]+)/config$", path)
            if m:
                dev_id = urllib.parse.unquote(m.group(1))
                dev = ctx.discovery.get_device(dev_id)
                if not dev:
                    return self._send_error_json("Device not found", 404)
                allowed = ("label", "ssh_user", "ssh_port", "use_sudo_podman", "notes", "ssh_enabled")
                patch = {k: body[k] for k in allowed if k in body}
                updated = ctx.store.set_node_config(dev["id"], patch)
                if "custom_ports" in body and isinstance(body["custom_ports"], list):
                    cfg = ctx.store.get_config()
                    cpbh = dict(cfg.get("custom_ports_by_host") or {})
                    cpbh[dev["id"]] = [int(p) for p in body["custom_ports"] if str(p).isdigit() and 1 <= int(p) <= 65535]
                    ctx.store.update_config({"custom_ports_by_host": cpbh})
                ctx.discovery.trigger_scan()
                return self._send_json({"ok": True, "node_config": updated})

            m = re.match(r"^/api/nodes/([^/]+)/proxmox/config$", path)
            if m:
                dev = ctx.discovery.get_device(urllib.parse.unquote(m.group(1)))
                if not dev:
                    return self._send_error_json("Device not found", 404)
                pve_cfg = ctx.proxmox.save_credentials(
                    dev["id"],
                    token_id=str(body.get("token_id") or ""),
                    token_secret=str(body.get("token_secret") or ""),
                    port=int(body.get("port") or 8006),
                    node_name=str(body.get("node_name") or ""),
                )
                ov = ctx.proxmox.get_overview(dev)
                if ov.get("ok"):
                    ev = ctx.store.add_event("success", "proxmox", f"Proxmox VE API linked on {dev['name']} (PVE {ov.get('version')})")
                    ctx.sse.publish("event", ev)
                ctx.discovery.trigger_scan()
                return self._send_json({"ok": bool(ov.get("ok")), "pve_config": pve_cfg, "overview": ov, "error": ov.get("error", "")})

            if path == "/api/updates/fleet-check":
                result = ctx.automation.run_fleet_update_check()
                # Also publish a notification summary when there are pending updates
                pending = int(result.get("pending_hosts") or 0)
                if pending > 0:
                    # summary notification (deduped by count+pending)
                    total = sum(int(r.get("count") or 0) for r in result.get("results", []))
                    ctx.monitoring.notify(
                        key=f"updates-summary:{pending}:{total}",
                        title="Fleet updates pending",
                        message=f"{pending} host(s) have updates available ({total} packages total). Review in Updates & SSH.",
                        severity="warning",
                        category="updates",
                        meta={"pending_hosts": pending, "total_packages": total},
                        actionable=True,
                        action={"type": "open_updates"},
                        force=True,
                    )
                return self._send_json(result)

            if path == "/api/notifications/read":
                ids = body.get("ids") if isinstance(body.get("ids"), list) else None
                all_read = bool(body.get("all", False))
                changed = ctx.store.mark_notifications_read(ids=ids, all_read=all_read)
                return self._send_json({"ok": True, "changed": changed, "unread": len([n for n in ctx.store.get_notifications(400) if not n.get("read")])})

            if path == "/api/notifications/clear":
                ctx.store.clear_notifications()
                return self._send_json({"ok": True})

            if path == "/api/automations/command":
                target_ids = body.get("targets") or []
                command = str(body.get("command") or "")
                return self._send_json(ctx.automation.run_fleet_command(target_ids, command))

            if path == "/api/automations/policies":
                pol = ctx.automation.upsert_policy(body)
                ev = ctx.store.add_event("info", "automation", f"Saved policy: {pol['name']}")
                ctx.sse.publish("event", ev)
                return self._send_json({"ok": True, "policy": pol})

            m = re.match(r"^/api/automations/policies/([^/]+)/toggle$", path)
            if m:
                pid = urllib.parse.unquote(m.group(1))
                return self._send_json(ctx.automation.toggle_policy(pid, bool(body.get("enabled", False))))

            m = re.match(r"^/api/automations/policies/([^/]+)/run$", path)
            if m:
                pid = urllib.parse.unquote(m.group(1))
                return self._send_json(ctx.automation.run_policy(pid, trigger="manual"))

            m = re.match(r"^/api/automations/policies/([^/]+)/delete$", path)
            if m:
                pid = urllib.parse.unquote(m.group(1))
                return self._send_json(ctx.automation.delete_policy(pid))

            if path == "/api/ha/core/action":
                action = str(body.get("action") or "").strip()
                res = ctx.ha.core_action(ctx.discovery.get_all_devices(), action)
                ev = ctx.store.add_event("success" if res.get("ok") else "error", "homeassistant", f"HA core {action}")
                ctx.sse.publish("event", ev)
                return self._send_json(res)

            m = re.match(r"^/api/ha/addons/([^/]+)/action$", path)
            if m:
                slug = urllib.parse.unquote(m.group(1))
                action = str(body.get("action") or "").strip()
                res = ctx.ha.addon_action(ctx.discovery.get_all_devices(), slug, action)
                ev = ctx.store.add_event("success" if res.get("ok") else "error", "homeassistant", f"HA add-on {slug}: {action}")
                ctx.sse.publish("event", ev)
                return self._send_json(res)

            m = re.match(r"^/api/nodes/([^/]+)/proxmox/snapshots$", path)
            if m:
                dev = ctx.discovery.get_device(urllib.parse.unquote(m.group(1)))
                if not dev:
                    return self._send_error_json("Device not found", 404)
                op = str(body.get("op") or "create").strip()
                node_name = str(body.get("node") or "Carl").strip()
                gtype = str(body.get("type") or "qemu").strip()
                vmid = int(body.get("vmid") or 100)
                snapname = str(body.get("snapname") or "").strip()
                if op == "create":
                    res = ctx.proxmox.create_snapshot(dev, node_name, gtype, vmid, snapname, str(body.get("description") or ""))
                elif op == "rollback":
                    res = ctx.proxmox.rollback_snapshot(dev, node_name, gtype, vmid, snapname)
                elif op == "delete":
                    res = ctx.proxmox.delete_snapshot(dev, node_name, gtype, vmid, snapname)
                else:
                    return self._send_error_json(f"Unsupported snapshot op: {op}", 400)
                ev = ctx.store.add_event("success" if res.get("ok") else "error", "proxmox", f"{dev['name']}: snapshot {op} {snapname} ({gtype}/{vmid})")
                ctx.sse.publish("event", ev)
                return self._send_json(res)

            m = re.match(r"^/api/nodes/([^/]+)/proxmox/backup$", path)
            if m:
                dev = ctx.discovery.get_device(urllib.parse.unquote(m.group(1)))
                if not dev:
                    return self._send_error_json("Device not found", 404)
                node_name = str(body.get("node") or "Carl").strip()
                vmid = int(body.get("vmid") or 100)
                storage = str(body.get("storage") or "local").strip()
                res = ctx.proxmox.start_backup(dev, node_name, vmid, storage=storage)
                ev = ctx.store.add_event("success" if res.get("ok") else "error", "proxmox", f"{dev['name']}: backup vmid {vmid} -> {storage}")
                ctx.sse.publish("event", ev)
                return self._send_json(res)

            m = re.match(r"^/api/nodes/([^/]+)/proxmox/guests/([^/]+)/([0-9]+)/action$", path)
            if m:
                dev = ctx.discovery.get_device(urllib.parse.unquote(m.group(1)))
                gtype = urllib.parse.unquote(m.group(2))
                vmid = int(m.group(3))
                if not dev:
                    return self._send_error_json("Device not found", 404)
                node_name = str(body.get("node") or dev["name"]).strip()
                action = str(body.get("action") or "").strip()
                res = ctx.proxmox.guest_action(dev, node_name, gtype, vmid, action)
                ev = ctx.store.add_event(
                    "success" if res.get("ok") else "error",
                    "proxmox",
                    f"{dev['name']}: {gtype}/{vmid} {action}",
                )
                ctx.sse.publish("event", ev)
                return self._send_json(res)

            m = re.match(r"^/api/nodes/([^/]+)/ssh/test$", path)
            if m:
                dev = ctx.discovery.get_device(urllib.parse.unquote(m.group(1)))
                if not dev:
                    return self._send_error_json("Device not found", 404)
                res = ctx.ssh.test_connection(dev)
                if res.get("ok"):
                    ev = ctx.store.add_event("success", "ssh", f"SSH verified on {dev['name']} ({res.get('user')}@{res.get('host')})")
                    ctx.sse.publish("event", ev)
                    ctx.discovery.trigger_scan()
                return self._send_json(res)

            m = re.match(r"^/api/nodes/([^/]+)/podman/containers/([^/]+)/action$", path)
            if m:
                dev = ctx.discovery.get_device(urllib.parse.unquote(m.group(1)))
                cid = urllib.parse.unquote(m.group(2))
                action = str(body.get("action") or "").strip()
                if not dev:
                    return self._send_error_json("Device not found", 404)
                res = ctx.podman.container_action(dev, cid, action)
                lvl = "success" if res.get("ok") else "error"
                ev = ctx.store.add_event(lvl, "podman", f"{dev['name']}: podman {action} {cid} -> {'ok' if res.get('ok') else res.get('error')}")
                ctx.sse.publish("event", ev)
                return self._send_json(res)

            m = re.match(r"^/api/nodes/([^/]+)/podman/pull$", path)
            if m:
                dev = ctx.discovery.get_device(urllib.parse.unquote(m.group(1)))
                if not dev:
                    return self._send_error_json("Device not found", 404)
                image = str(body.get("image") or "").strip()
                res = ctx.podman.pull_image(dev, image)
                ev = ctx.store.add_event("success" if res.get("ok") else "error", "podman", f"{dev['name']}: pull {image}")
                ctx.sse.publish("event", ev)
                return self._send_json(res)

            m = re.match(r"^/api/nodes/([^/]+)/podman/run$", path)
            if m:
                dev = ctx.discovery.get_device(urllib.parse.unquote(m.group(1)))
                if not dev:
                    return self._send_error_json("Device not found", 404)
                res = ctx.podman.run_container(dev, body)
                ev = ctx.store.add_event(
                    "success" if res.get("ok") else "error",
                    "podman",
                    f"{dev['name']}: deploy {body.get('name') or body.get('image')}",
                )
                ctx.sse.publish("event", ev)
                if res.get("ok"):
                    ctx.discovery.trigger_scan()
                return self._send_json(res)

            m = re.match(r"^/api/nodes/([^/]+)/podman/prune$", path)
            if m:
                dev = ctx.discovery.get_device(urllib.parse.unquote(m.group(1)))
                if not dev:
                    return self._send_error_json("Device not found", 404)
                res = ctx.podman.prune_images(dev)
                ev = ctx.store.add_event("info" if res.get("ok") else "error", "podman", f"{dev['name']}: image prune")
                ctx.sse.publish("event", ev)
                return self._send_json(res)

            m = re.match(r"^/api/nodes/([^/]+)/podman/auto-update$", path)
            if m:
                dev = ctx.discovery.get_device(urllib.parse.unquote(m.group(1)))
                if not dev:
                    return self._send_error_json("Device not found", 404)
                dry_run = bool(body.get("dry_run", True))
                res = ctx.podman.auto_update(dev, dry_run=dry_run)
                mode = "dry-run" if dry_run else "apply"
                ev = ctx.store.add_event("info" if res.get("ok") else "warning", "updates", f"{dev['name']}: podman auto-update ({mode})")
                ctx.sse.publish("event", ev)
                return self._send_json(res)

            m = re.match(r"^/api/nodes/([^/]+)/updates$", path)
            if m:
                dev = ctx.discovery.get_device(urllib.parse.unquote(m.group(1)))
                if not dev:
                    return self._send_error_json("Device not found", 404)
                apply_flag = bool(body.get("apply", False))
                res = ctx.podman.system_updates(dev, apply=apply_flag)
                ev = ctx.store.add_event(
                    "success" if res.get("ok") else "warning",
                    "updates",
                    f"{dev['name']}: system updates {'applied' if apply_flag else 'checked'}",
                )
                ctx.sse.publish("event", ev)
                return self._send_json(res)

            if path.startswith("/api/life/"):
                return self._handle_life_post(path, body)

            self._send_error_json("Not found", 404)

        def _handle_life_post(self, path: str, body: dict[str, Any]) -> None:
            life = ctx.life
            try:
                if path == "/api/life/members":
                    res = life.add_member(str(body.get("name") or ""), str(body.get("role") or "member"))
                elif path == "/api/life/members/delete":
                    res = life.delete_member(int(body.get("id") or 0))
                elif path == "/api/life/chores":
                    res = life.save_chore(body)
                elif path == "/api/life/chores/delete":
                    res = life.delete_chore(int(body.get("id") or 0))
                elif path == "/api/life/chores/toggle":
                    res = life.toggle_chore(int(body.get("user_id") or 0), int(body.get("chore_id") or 0), body.get("day"))
                elif path == "/api/life/chores/complete-room":
                    res = life.complete_room(int(body.get("user_id") or 0), str(body.get("room") or ""), body.get("day"))
                elif path == "/api/life/assignments":
                    ids = [int(x) for x in (body.get("chore_ids") or [])]
                    res = life.save_assignments(int(body.get("user_id") or 0), ids)
                elif path == "/api/life/rooms":
                    res = life.save_room(body)
                elif path == "/api/life/rooms/delete":
                    res = life.delete_room(str(body.get("key") or ""))
                elif path == "/api/life/rewards":
                    res = life.save_reward(body)
                elif path == "/api/life/rewards/delete":
                    res = life.delete_reward(int(body.get("id") or 0))
                elif path == "/api/life/rewards/redeem":
                    res = life.redeem_reward(int(body.get("user_id") or 0), int(body.get("reward_id") or 0))
                elif path == "/api/life/redemptions/resolve":
                    res = life.resolve_redemption(int(body.get("id") or 0), str(body.get("action") or ""))
                elif path == "/api/life/mode":
                    res = life.set_mode(str(body.get("mode") or ""))
                elif path == "/api/life/skills/unlock":
                    res = life.unlock_skill(int(body.get("user_id") or 0), int(body.get("skill_id") or 0))
                elif path == "/api/life/pets":
                    res = life.save_pet(body)
                elif path == "/api/life/pets/delete":
                    res = life.delete_pet(int(body.get("id") or 0))
                elif path == "/api/life/pets/event":
                    res = life.add_pet_event(body)
                elif path == "/api/life/vehicles":
                    res = life.save_vehicle(body)
                elif path == "/api/life/vehicles/delete":
                    res = life.delete_vehicle(int(body.get("id") or 0))
                elif path == "/api/life/vehicles/event":
                    res = life.add_vehicle_event(body)
                elif path == "/api/life/errands":
                    res = life.save_errand(body)
                elif path == "/api/life/errands/update":
                    res = life.update_errand(int(body.get("id") or 0), body)
                elif path == "/api/life/errands/delete":
                    res = life.delete_errand(int(body.get("id") or 0))
                elif path == "/api/life/events":
                    res = life.save_event(body)
                elif path == "/api/life/events/delete":
                    res = life.delete_event(int(body.get("id") or 0))
                else:
                    return self._send_error_json("Not found", 404)
            except ValueError as exc:
                return self._send_error_json(str(exc), 400)
            except Exception as exc:
                return self._send_error_json(str(exc), 500)
            ev = ctx.store.add_event("info", "life", f"Life: {path.split('/api/life/')[-1]}")
            ctx.sse.publish("event", ev)
            uid = body.get("user_id")
            state = life.get_state(user_id=int(uid) if uid else None)
            return self._send_json({**res, "state": state})

        def _handle_file_push(self) -> None:
            cfg = ctx.store.get_config()
            max_mb = int(cfg.get("file_push", {}).get("max_upload_mb", 256))
            max_bytes = max_mb * 1024 * 1024
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return self._send_error_json("Empty upload", 400)
            if length > max_bytes:
                return self._send_error_json(f"Upload exceeds {max_mb} MB limit", 413)

            ctype = self.headers.get("Content-Type", "")
            raw = self.rfile.read(length)
            try:
                fields, files = parse_multipart(ctype, raw)
            except Exception as exc:
                return self._send_error_json(f"Invalid multipart upload: {exc}", 400)

            if not files:
                return self._send_error_json("No files provided", 400)

            target_ids = fields.get("targets", [])
            if len(target_ids) == 1 and target_ids[0].startswith("["):
                try:
                    target_ids = json.loads(target_ids[0])
                except Exception:
                    pass
            if not target_ids:
                return self._send_error_json("Select at least one target device", 400)

            transport = (fields.get("transport", ["auto"])[0] or "auto").strip().lower()
            if transport not in ("auto", "taildrop", "scp"):
                transport = "auto"
            dest_path = (fields.get("dest_path", [cfg.get("file_push", {}).get("default_dest", "~/incoming")])[0] or "~/incoming").strip()

            targets: list[dict[str, Any]] = []
            for tid in target_ids:
                if tid == "__all_online__":
                    targets = [d for d in ctx.discovery.get_all_devices() if d.get("online")]
                    break
                dev = ctx.discovery.get_device(str(tid))
                if dev:
                    targets.append(dev)
            if not targets:
                return self._send_error_json("No matching target devices found", 404)

            job_id, saved_paths = ctx.pusher.save_uploaded_files(files)
            record = ctx.pusher.push_files(job_id, saved_paths, targets, transport=transport, dest_path=dest_path)
            self._send_json({"ok": True, "transfer": record})

    return DashboardHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="Homelab Command Dashboard")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8787, help="Port to listen on (default: 8787)")
    parser.add_argument("--token", default="", help="Optional bearer token for API access")
    args = parser.parse_args()

    ctx = AppContext(auth_token=args.token)
    ctx.discovery.start()
    ctx.automation.start()
    ctx.roman.start()

    server = ThreadingHTTPServer((args.host, args.port), make_handler(ctx))
    server.daemon_threads = True

    def _shutdown(signum: int, frame: Any) -> None:
        ctx.discovery.stop()
        ctx.automation.stop()
        ctx.roman.stop()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    print(f"Homelab Command Dashboard listening on http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    finally:
        ctx.discovery.stop()
        server.server_close()


if __name__ == "__main__":
    main()
