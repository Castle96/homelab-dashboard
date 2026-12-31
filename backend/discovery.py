"""Tailnet discovery, port scanning, HTTP/TLS app fingerprinting, and live event loop."""
from __future__ import annotations

import concurrent.futures
import json
import re
import socket
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from .config import Store, DEFAULT_SCAN_PORTS, DEFAULT_CONFIG

TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
TAG_RE = re.compile(r"<[^>]+>")
WHITESPACE_RE = re.compile(r"\s+")
DOCKER_PORT_RE = re.compile(r":(\d+)(?:-\d+)?->(\d+)/(tcp|udp)")

BODY_MAX_BYTES = 32768
HTTP_TIMEOUT = 1.8

KNOWN_PORT_LABELS: dict[int, tuple[str, str]] = {
    22: ("SSH", "system"),
    53: ("DNS", "network"),
    80: ("HTTP", "web"),
    81: ("Nginx Proxy Manager", "proxy"),
    111: ("RPCBind", "storage"),
    443: ("HTTPS", "web"),
    445: ("SMB", "storage"),
    631: ("CUPS", "system"),
    1883: ("MQTT", "iot"),
    2049: ("NFS", "storage"),
    2222: ("SSH (Alt)", "system"),
    2283: ("Immich", "photos"),
    2375: ("Docker/Podman API", "containers"),
    2376: ("Docker/Podman TLS", "containers"),
    3000: ("Web App", "app"),
    3001: ("Uptime Kuma / Web", "monitoring"),
    3128: ("SPICE / HTTP Proxy", "proxy"),
    3306: ("MySQL / MariaDB", "database"),
    4533: ("Navidrome", "media"),
    5432: ("PostgreSQL", "database"),
    6379: ("Redis", "database"),
    8006: ("Proxmox VE", "hypervisor"),
    8123: ("Home Assistant", "homeassistant"),
    8191: ("FlareSolverr", "tools"),
    9090: ("Prometheus", "monitoring"),
    9696: ("Prowlarr", "media"),
}

# Ports that speak another protocol. Do not send an HTTP request to them.
TCP_ONLY_PORTS = {
    22, 53, 111, 445, 2049, 2222, 3128, 3306, 5432, 5672, 6379, 11211, 27017,
}
SSH_PORTS = {22, 2222}
HTTPS_FIRST_PORTS = {443, 8443, 9443, 8006, 2376, 32400}

SERVICE_PORTS = {53, 445, 1883, 2049, 3128, 3306, 5432, 6379}

SAFE_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.:-]*$")
SAFE_CONTAINER_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")

_HTTPS_CTX = ssl._create_unverified_context()


def _human_bytes(num: float) -> str:
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if num < 1024:
            return f"{num:3.1f} {unit}"
        num /= 1024
    return f"{num:3.1f} TB"


def _clean_dns(dns: str) -> str:
    return str(dns or "").rstrip(".")


def _short_name(dns: str, host: str) -> str:
    if dns:
        return dns.split(".")[0]
    return host or ""


# App detection rules: evaluated in order; first matching rule wins.
# Each rule is (title_keywords_or_re, category, subcategory).
_APP_DETECTION_RULES: list[tuple[Any, str, str]] = [
    (r"\bport \d+", "Port", "service"),
    ({"web app", "http app", "https app", "web / api", "web", "http", "https"}, "Web App", "service"),
    ("immich", "Immich", "photos"),
    ({"home assistant", "homeassistant", "ha"}, "Home Assistant", "homeassistant"),
    ("plex", "Plex", "media"),
    ("jellyfin", "Jellyfin", "media"),
    ("holyarrs", "HolyArrs", "media"),
    ("prowlarr", "Prowlarr", "media"),
    ("qbittorrent", "qBittorrent", "media"),
    ("flaresolverr", "FlareSolverr", "tools"),
    ({"jupyter", "notebook"}, "Jupyter", "service"),
    ({"sonarr", "radarr", "bazarr", "lidarr"}, "Media Manager", "service"),
    ("transmission", "Transmission", "service"),
    ({"gitea", "gitlab", "bitbucket"}, "Git Host", "service"),
    ({"npm", "yarn", "pnpm"}, "Package Manager", "service"),
    ({"cron", "schedule"}, "Scheduled Task", "service"),
    ({"docker", "container"}, "Container", "service"),
    ("api", "API", "service"),
    ({"smtp", "mail"}, "Mail", "service"),
    ("ssh", "SSH", "service"),
    ("ftp", "FTP", "service"),
    ({"nfs", "smb", "cifs"}, "File Share", "storage"),
    ("tailscale", "Tailscale", "service"),
    ({"copr", "dnf", "apt", "yum"}, "Package Manager", "service"),
]

_GENERIC_CATEGORIES = {"Unknown", "Web App", "Port", "HTTP", "HTTPS"}
_WEB_GENERIC_KEYWORDS = {"web app", "http app", "https app", "web / api", "web", "http", "https"}


def _detect_app_category(title: str, server: str, port: int) -> tuple[str, str]:
    """Detect app category and subcategory from title and server header."""
    sl: str = (title or "").lower()
    ss: str = (server or "").lower()

    for keywords, cat, sub in _APP_DETECTION_RULES:
        if isinstance(keywords, str):
            try:
                matched = bool(re.search(keywords, sl)) or bool(re.search(keywords, ss))
            except re.error:
                matched = keywords in sl or keywords in ss
        elif isinstance(keywords, set):
            # Generic web words are only a hint from the page title. Server headers
            # such as "BaseHTTP Python/3.15" must not match them.
            server_keywords = [kw for kw in keywords if kw not in _WEB_GENERIC_KEYWORDS]
            matched = any(kw in sl for kw in keywords) or any(kw in ss for kw in server_keywords)
        else:
            matched = bool(keywords.search(sl)) or bool(keywords.search(ss))
        if matched:
            return (cat, sub)

    return ("Unknown", "service")


def _label_for_port(port: int) -> tuple[str, str]:
    known = KNOWN_PORT_LABELS.get(port)
    if known:
        return known
    return (f"Port {port}", "service")


def _classify(port: int, title: str, server: str) -> tuple[str, str]:
    """Pick a display name and category from the title, server header and port."""
    label, label_cat = KNOWN_PORT_LABELS.get(port, ("", ""))
    if title or server:
        cat, sub = _detect_app_category(title, server, port)
    else:
        cat, sub = ("Unknown", "service")
    if cat not in _GENERIC_CATEGORIES:
        return cat, sub
    if label:
        return label, label_cat
    if cat in ("Web App", "HTTP", "HTTPS"):
        return cat, sub
    return f"Port {port}", "service"


def _tcp_connect(ip: str, port: int, timeout: float) -> int | None:
    start = time.monotonic()
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return int((time.monotonic() - start) * 1000)
    except OSError:
        return None


def _read_banner(ip: str, port: int, timeout: float = 0.8) -> str:
    try:
        with socket.create_connection((ip, port), timeout=timeout) as s:
            s.settimeout(timeout)
            data = s.recv(256)
            return data.decode("latin-1", errors="replace").strip()
    except OSError:
        return ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Return redirect responses as-is. Do not follow them."""

    def redirect_request(self, req: Any, fp: Any, code: Any, msg: Any, headers: Any, newurl: Any) -> None:
        return None


def _http_fetch(scheme: str, ip: str, port: int, host_header: str, timeout: float = HTTP_TIMEOUT) -> dict[str, Any] | None:
    """Send one GET request. Return status, headers and a body chunk, or None on error."""
    url = f"{scheme}://{ip}:{port}/"
    req = urllib.request.Request(
        url,
        method="GET",
        headers={
            "User-Agent": "HomelabDashboard/1.0",
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            "Host": host_header or ip,
            "Connection": "close",
        },
    )
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=_HTTPS_CTX), _NoRedirect())

    def _headers(hdrs: Any) -> dict[str, str]:
        out: dict[str, str] = {}
        for name in ("Server", "Location", "Content-Type", "X-Powered-By"):
            try:
                val = hdrs.get(name) if hdrs is not None else None
            except Exception:
                val = None
            if val:
                out[name.lower()] = str(val)[:200]
        return out

    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(BODY_MAX_BYTES)
            return {"status": int(resp.status), "headers": _headers(resp.headers), "body": raw}
    except urllib.error.HTTPError as e:
        try:
            raw = e.read(16384)
        except Exception:
            raw = b""
        return {"status": int(e.code), "headers": _headers(e.headers), "body": raw}
    except Exception:
        return None


def _parse_port_label(text: str, cname: str, image: str, port_map: dict[int, dict[str, str]]) -> None:
    """Parse a string such as `0.0.0.0:8080->80/tcp` or `8080->80/tcp`."""
    for m in DOCKER_PORT_RE.finditer(text):
        if m.group(3) != "tcp":
            continue
        try:
            host_port = int(m.group(1))
        except ValueError:
            continue
        port_map.setdefault(host_port, {"name": cname, "image": image, "container_port": m.group(2)})


class DiscoveryEngine:
    """Continuously monitors tailnet peers, tailnet services, and open applications."""

    def __init__(self, store: Store, publish: Callable[[str, dict[str, Any]], None],
                 ssh_mgr: Any = None, proxmox_mgr: Any = None,
                 monitoring: Any = None) -> None:
        self.store = store
        self.publish = publish
        self.ssh = ssh_mgr
        self.proxmox = proxmox_mgr
        self.monitoring = monitoring
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread = None
        self.devices: dict[str, dict[str, Any]] = {}
        self.services: list[dict[str, Any]] = []
        self.service_apps: list[dict[str, Any]] = []
        self.excluded_devices: list[dict[str, Any]] = []
        self.tailnet_info: dict[str, Any] = {}
        self.last_tailnet_scan: float = 0
        self.last_port_scan: float = 0
        self.last_error: str = ""
        self.scanning: bool = False
        self._initialized: bool = False
        self._known_app_keys: set[str] = set()
        self._latency_history: dict[str, list[dict[str, Any]]] = {}
        self._container_cache: dict[str, tuple[float, dict[int, dict[str, str]], int, int]] = {}
        self._force_scan = threading.Event()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_loop, name="discovery-loop", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def trigger_scan(self) -> None:
        self._force_scan.set()

    def _run_loop(self) -> None:
        try:
            self.scan_now(full_ports=True)
        except Exception:
            pass
        last_tail = time.monotonic()
        last_ports = time.monotonic()
        while not self._stop.is_set():
            cfg = self.store.get_config()
            tail_iv = max(10, int(cfg.get("tailnet_poll_seconds", 25)))
            port_iv = max(20, int(cfg.get("port_scan_seconds", 60)))
            now = time.monotonic()
            wait_s = min(
                max(0.5, tail_iv - (now - last_tail)),
                max(0.5, port_iv - (now - last_ports)),
                2.0,
            )
            self._force_scan.wait(timeout=wait_s)
            if self._stop.is_set():
                break
            forced = self._force_scan.is_set()
            self._force_scan.clear()
            now = time.monotonic()
            if forced or (now - last_ports) >= port_iv:
                try:
                    self.scan_now(full_ports=True)
                except Exception:
                    pass
                last_tail = time.monotonic()
                last_ports = time.monotonic()
            elif (now - last_tail) >= tail_iv:
                try:
                    self.scan_now(full_ports=False)
                except Exception:
                    pass
                last_tail = time.monotonic()

    # --- Scanning ---

    def scan_now(self, full_ports: bool = True) -> dict[str, Any]:
        """Run a full or light scan across all online devices."""
        with self._lock:
            if self.scanning:
                return self.get_snapshot()
            self.scanning = True
        self.publish("scan_state", {"scanning": True})

        cfg = self.store.get_config()
        owner_email = str(cfg.get("owner_email", "kcastle96@gmail.com"))
        now = time.time()

        try:
            raw = self._fetch_tailscale_status()
            self.last_error = ""
        except Exception as exc:
            with self._lock:
                self.last_error = str(exc)
                self.scanning = False
            self.publish("scan_state", {"scanning": False, "error": str(exc)})
            self.store.add_event("error", "tailnet", f"Tailscale status check failed: {exc}")
            return self.get_snapshot()

        try:
            user_map = raw.get("User") or {}
            tailnet_meta = {
                "name": (raw.get("CurrentTailnet") or {}).get("Name", owner_email),
                "magic_dns_suffix": raw.get("MagicDNSSuffix", ""),
                "magic_dns_enabled": (raw.get("CurrentTailnet") or {}).get("MagicDNSEnabled", False),
                "backend_state": raw.get("BackendState", "Unknown"),
                "version": raw.get("Version", ""),
                "owner_email": owner_email,
            }

            new_devices: dict[str, dict[str, Any]] = {}
            excluded: list[dict[str, Any]] = []

            def _convert_node(node: dict[str, Any], is_self: bool) -> dict[str, Any]:
                ips = node.get("TailscaleIPs") or []
                ipv4 = next((ip for ip in ips if "." in ip), ips[0] if ips else "")
                dns = _clean_dns(node.get("DNSName", ""))
                display = _short_name(dns, str(node.get("HostName", ipv4)))
                node_id = str(node.get("ID", dns or ipv4))
                uid = str(node.get("UserID", ""))
                user_info = user_map.get(uid, {})
                node_cfg = self.store.get_node_config(node_id)
                taildrop_ok = is_self or (node.get("TaildropTarget") == 1 and not node.get("NoFileSharingReason"))
                return {
                    "id": node_id,
                    "name": node_cfg.get("label") or str(node.get("HostName") or display),
                    "hostname": str(node.get("HostName") or display),
                    "short_name": display,
                    "dns_name": dns,
                    "ip": ipv4,
                    "ips": ips,
                    "os": str(node.get("OS", "unknown")),
                    "owner": str(user_info.get("LoginName", owner_email)),
                    "owner_display": str(user_info.get("DisplayName", "")),
                    "online": bool(node.get("Online", False)),
                    "is_self": is_self,
                    "active": bool(node.get("Active", False)),
                    "relay": str(node.get("Relay", "")),
                    "rx_bytes": int(node.get("RxBytes", 0) or 0),
                    "tx_bytes": int(node.get("TxBytes", 0) or 0),
                    "last_seen": str(node.get("LastSeen", "")),
                    "created": str(node.get("Created", "")),
                    "key_expiry": str(node.get("KeyExpiry", "")),
                    "exit_node": bool(node.get("ExitNode", False)),
                    "exit_node_option": bool(node.get("ExitNodeOption", False)),
                    "taildrop_ready": bool(taildrop_ok),
                    "taildrop_target_code": node.get("TaildropTarget", 0),
                    "no_file_sharing_reason": str(node.get("NoFileSharingReason", "")),
                    "ssh_enabled": bool(node_cfg.get("ssh_enabled", False)),
                    "ssh_user": node_cfg.get("ssh_user") or cfg.get("ssh", {}).get("default_user", "kyle"),
                    "ssh_port": int(node_cfg.get("ssh_port") or cfg.get("ssh", {}).get("default_port", 22)),
                    "use_sudo_podman": bool(node_cfg.get("use_sudo_podman", cfg.get("ssh", {}).get("use_sudo_podman", False))),
                    "pve_enabled": bool(node_cfg.get("pve_enabled", False)),
                    "pve_configured": bool(node_cfg.get("pve_token_id") and node_cfg.get("pve_token_secret")),
                    "notes": node_cfg.get("notes", ""),
                    "tags": list(node.get("Tags") or []),
                    "ports": [],
                    "apps": [],
                    "ssh_banner": "",
                    "runtime": "local" if is_self else ("proxmox" if node_cfg.get("pve_enabled") else ""),
                    "containers_running": 0,
                    "containers_total": 0,
                    "pve_guests": [],
                    "host_metrics": None,
                }

            self_node = raw.get("Self")
            if isinstance(self_node, dict):
                d = _convert_node(self_node, True)
                new_devices[d["id"]] = d

            for peer in (raw.get("Peer") or {}).values():
                if not isinstance(peer, dict):
                    continue
                uid = str(peer.get("UserID", ""))
                user_info = user_map.get(uid, {})
                if _is_excluded_device(peer, owner_email, user_map, cfg):
                    excluded.append({
                        "name": str(peer.get("HostName") or _short_name(peer.get("DNSName", ""), "")),
                        "dns_name": _clean_dns(peer.get("DNSName", "")),
                        "os": str(peer.get("OS", "")),
                        "owner": str(user_info.get("LoginName", "unknown")),
                        "online": bool(peer.get("Online", False)),
                    })
                    continue
                d = _convert_node(peer, False)
                new_devices[d["id"]] = d

            with self._lock:
                prev_devices = dict(self.devices)
                prev_services = list(self.services)
                prev_service_apps = list(self.service_apps)

            if not full_ports:
                for dev_id, dev in new_devices.items():
                    prev = prev_devices.get(dev_id)
                    if not prev:
                        continue
                    for key in ("ports", "apps", "ssh_banner", "runtime", "containers_running",
                                "containers_total", "pve_guests", "host_metrics"):
                        dev[key] = prev.get(key, dev[key])

            try:
                if self.monitoring:
                    self.monitoring.on_snapshot(prev_devices, new_devices)
            except Exception:
                pass

            services: list[dict[str, Any]] = list(prev_services)
            service_apps: list[dict[str, Any]] = list(prev_service_apps)

            if full_ports:
                base_ports = sorted({int(p) for p in cfg.get("scan_ports", []) if str(p).isdigit() and 1 <= int(p) <= 65535})
                custom_by_host = cfg.get("custom_ports_by_host") or {}
                overrides = cfg.get("app_overrides") or {}

                def _scan_device(dev: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
                    if not dev["online"] or not dev["ip"]:
                        return dev["id"], []
                    port_map, running, total = self._container_port_map(dev)
                    dev["containers_running"] = running
                    dev["containers_total"] = total
                    if not dev.get("runtime") and total > 0:
                        dev["runtime"] = "podman"

                    host_extra = custom_by_host.get(dev["id"]) or custom_by_host.get(dev["short_name"]) or []
                    ports = sorted(set(
                        base_ports
                        + [int(p) for p in host_extra if str(p).isdigit() and 1 <= int(p) <= 65535]
                        + list(port_map.keys())
                    ))
                    prev_open = {int(x["port"]) for x in (prev_devices.get(dev["id"], {}).get("ports") or [])}
                    retry_ports = prev_open | set(port_map.keys()) | {22, 80, 443, 2049, 8006, 5252}

                    def _probe_safe(p: int) -> dict[str, Any] | None:
                        try:
                            return self._probe_port(dev["ip"], dev["dns_name"], p, timeout=1.4, retries=1 if p in retry_ports else 0)
                        except Exception:
                            return None

                    found: list[dict[str, Any]] = []
                    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
                        for res in ex.map(_probe_safe, ports):
                            if res is not None:
                                found.append(res)
                    found.sort(key=lambda x: x["port"])
                    dev["ports"] = found

                    apps: list[dict[str, Any]] = []
                    for entry in found:
                        if entry["port"] in SSH_PORTS and entry.get("ssh_banner"):
                            dev["ssh_banner"] = entry["ssh_banner"]
                        cmeta = port_map.get(entry["port"])
                        if entry["http"] or entry["port"] in SERVICE_PORTS or cmeta:
                            app_key = f"{dev['id']}:{entry['port']}"
                            ov = overrides.get(app_key) or {}
                            detected_name = entry["name"]
                            detected_cat = entry["category"]
                            if cmeta:
                                c_label, c_cat = _detect_app_category(cmeta["name"] + " " + cmeta["image"], "", entry["port"])
                                generic_names = {"Web App", "HTTP App", "HTTPS App", "Web / API", "HTTPS", "HTTP"}
                                if detected_name.startswith("Port ") or detected_name in generic_names:
                                    detected_name = c_label
                                    detected_cat = c_cat
                                elif not entry.get("title") and c_cat != "service":
                                    detected_name = c_label
                                    detected_cat = c_cat
                            apps.append({
                                "key": app_key,
                                "device_id": dev["id"],
                                "device_name": dev["name"],
                                "device_ip": dev["ip"],
                                "dns_name": dev["dns_name"],
                                "port": entry["port"],
                                "name": ov.get("name") or detected_name,
                                "category": ov.get("category") or detected_cat,
                                "url": ov.get("url") or entry["url"],
                                "scheme": entry["scheme"],
                                "status": entry["status"],
                                "http": entry["http"],
                                "title": entry["title"],
                                "server": entry["server"],
                                "container_name": cmeta["name"] if cmeta else "",
                                "latency_ms": entry["tcp_ms"],
                                "healthy": entry["healthy"],
                                "hidden": bool(ov.get("hidden", False)),
                                "history": [],
                            })
                    # Mark a bare HTTP 80 redirect as redundant when HTTPS 443 exists on the same host.
                    has_443 = any(a["port"] == 443 and a["http"] for a in apps)
                    for a in apps:
                        if a["port"] == 80 and has_443 and (not a.get("title") or a["status"] in (301, 302, 307, 308)):
                            a["is_redirect_only"] = True
                    return dev["id"], apps

                def _scan_safe(dev: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
                    try:
                        return _scan_device(dev)
                    except Exception as exc:
                        try:
                            self.store.add_event("warning", "discovery", f"Scan failed on {dev.get('name')}: {exc}")
                        except Exception:
                            pass
                        return dev["id"], []

                online_devices = [d for d in new_devices.values() if d["online"] and d["ip"]]
                with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                    scan_results = list(pool.map(_scan_safe, online_devices))

                current_app_keys: set[str] = set()
                current_apps: list[dict[str, Any]] = []
                for dev_id, apps in scan_results:
                    dev = new_devices.get(dev_id)
                    if not dev:
                        continue
                    dev["apps"] = apps
                    for app in apps:
                        current_app_keys.add(app["key"])
                        current_apps.append(app)
                    with self._lock:
                        for app in apps:
                            hist = self._latency_history.setdefault(app["key"], [])
                            hist.append({"ts": now, "ms": app.get("latency_ms") or 0, "ok": bool(app.get("healthy"))})
                            if len(hist) > 20:
                                del hist[:-20]
                            app["history"] = list(hist)

                services, service_apps = self._probe_services(raw, new_devices)
                for app in service_apps:
                    current_app_keys.add(app["key"])
                    current_apps.append(app)
                svc_hist_keys = {f"svc:{s['fqdn']}" for s in services}
                with self._lock:
                    for k in list(self._latency_history.keys()):
                        if k not in current_app_keys and k not in svc_hist_keys:
                            del self._latency_history[k]

                if self._initialized:
                    added_keys = current_app_keys - self._known_app_keys
                    removed_keys = self._known_app_keys - current_app_keys
                    added_apps = [a for a in current_apps if a["key"] in added_keys]
                    removed_apps: list[dict[str, Any]] = []
                    for k in removed_keys:
                        prev_app = next(
                            (a for a in (prev_devices.get(k.split(":", 1)[0], {}).get("apps") or []) if a.get("key") == k),
                            None,
                        )
                        if prev_app is None:
                            prev_app = next((a for a in prev_service_apps if a.get("key") == k), None)
                        if prev_app:
                            removed_apps.append(prev_app)
                    self._known_app_keys = current_app_keys
                    for app in added_apps[:10]:
                        ev = self.store.add_event(
                            "success", "discovery",
                            f"Service detected: {app['name']} on {app['device_name']}:{app['port']}",
                            {"app_key": app["key"], "device_id": app.get("device_id"), "port": app.get("port")},
                        )
                        self.publish("event", ev)
                    for app in removed_apps[:10]:
                        dev = new_devices.get(app.get("device_id")) or prev_devices.get(app.get("device_id"))
                        if dev is not None and not dev.get("online"):
                            continue
                        ev = self.store.add_event(
                            "warning", "discovery",
                            f"Service no longer detected: {app['name']} on {app['device_name']}:{app['port']}",
                            {"app_key": app["key"], "device_id": app.get("device_id"), "port": app.get("port")},
                        )
                        self.publish("event", ev)
                    try:
                        if self.monitoring:
                            self.monitoring.on_app_changes(added_apps, removed_apps, new_devices)
                    except Exception:
                        pass
                else:
                    self._known_app_keys = current_app_keys
                self.last_port_scan = now

            with self._lock:
                self.tailnet_info = tailnet_meta
                self.devices = new_devices
                self.services = services
                self.service_apps = service_apps
                self.excluded_devices = excluded
                self.last_tailnet_scan = now
                self.scanning = False
                self._initialized = True

            snapshot = self.get_snapshot()
            self.publish("snapshot", snapshot)
            self.publish("scan_state", {"scanning": False})
            return snapshot

        except Exception as exc:
            with self._lock:
                self.scanning = False
                self.last_error = f"Scan failed: {exc}"
            self.publish("scan_state", {"scanning": False, "error": str(exc)})
            return self.get_snapshot()

    def _fetch_tailscale_status(self) -> dict[str, Any]:
        proc = subprocess.run(
            ["tailscale", "status", "--json"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or "tailscale status failed")
        return json.loads(proc.stdout)

    # --- Port and HTTP probing ---

    def _probe_http(self, ip: str, port: int, host_header: str, prefer_https: bool = False) -> dict[str, Any] | None:
        schemes = ("https", "http") if prefer_https else ("http", "https")
        for scheme in schemes:
            res = _http_fetch(scheme, ip, port, host_header)
            if res is not None:
                res["scheme"] = scheme
                return res
        return None

    def _probe_port(self, ip: str, dns: str, port: int, timeout: float = 1.4, retries: int = 0) -> dict[str, Any] | None:
        """Probe one TCP port. On success, identify the HTTP app when possible."""
        tcp_ms: int | None = None
        for _ in range(retries + 1):
            tcp_ms = _tcp_connect(ip, port, timeout)
            if tcp_ms is not None:
                break
        if tcp_ms is None:
            return None

        label, label_cat = _label_for_port(port)
        entry: dict[str, Any] = {
            "port": port,
            "tcp_ms": tcp_ms,
            "http": False,
            "healthy": True,
            "status": "open",
            "title": "",
            "server": "",
            "scheme": "",
            "url": "",
            "name": label,
            "category": label_cat,
            "location": "",
            "ssh_banner": "",
        }
        if port in SSH_PORTS:
            entry["ssh_banner"] = _read_banner(ip, port)
            return entry
        if port in TCP_ONLY_PORTS:
            return entry

        host_header = dns or ip
        res = self._probe_http(ip, port, host_header, prefer_https=port in HTTPS_FIRST_PORTS)
        if res is None:
            return entry

        scheme = str(res["scheme"])
        code = int(res["status"])
        headers = res.get("headers") or {}
        body = res.get("body") or b""
        ctype = str(headers.get("content-type") or "").lower()
        title = ""
        if body and (not ctype or any(t in ctype for t in ("html", "xml", "text"))):
            text = body.decode("utf-8", errors="replace")
            m = TITLE_RE.search(text)
            if m:
                title = WHITESPACE_RE.sub(" ", TAG_RE.sub("", m.group(1))).strip()[:120]
        server = str(headers.get("server") or "")
        name, category = _classify(port, title, server)
        host_for_url = (dns or ip).rstrip(".")
        default_port = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
        port_part = "" if default_port else f":{port}"
        entry.update({
            "http": True,
            "healthy": code < 500,
            "status": code,
            "title": title,
            "server": server,
            "scheme": scheme,
            "url": f"{scheme}://{host_for_url}{port_part}",
            "name": name,
            "category": category,
            "location": str(headers.get("location") or ""),
        })
        return entry

    # --- Container port maps (Podman / Docker over local or SSH) ---

    def _container_port_map(self, dev: dict[str, Any]) -> tuple[dict[int, dict[str, str]], int, int]:
        """Return ({host_port: {name, image, container_port}}, running_count, total_count)."""
        if not self.ssh or (not dev.get("is_self") and not dev.get("ssh_enabled")):
            return {}, 0, 0
        dev_id = str(dev.get("id") or "")
        now = time.monotonic()
        with self._lock:
            cached = self._container_cache.get(dev_id)
            if cached and (now - cached[0]) < 45:
                return cached[1], cached[2], cached[3]

        cmd = (
            "if command -v podman >/dev/null 2>&1; then podman ps -a --format json 2>/dev/null; "
            "elif command -v docker >/dev/null 2>&1; then docker ps -a --format '{{json .}}' 2>/dev/null; fi"
        )
        try:
            proc = self.ssh.run_remote(dev, cmd, timeout=10)
            out = (proc.stdout or "").strip()
        except Exception:
            return {}, 0, 0
        if not out:
            return {}, 0, 0

        containers: list[dict[str, Any]] = []
        if out.startswith("["):
            try:
                parsed = json.loads(out)
                if isinstance(parsed, list):
                    containers = [c for c in parsed if isinstance(c, dict)]
            except Exception:
                containers = []
        else:
            for line in out.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if isinstance(obj, dict):
                    containers.append(obj)

        port_map: dict[int, dict[str, str]] = {}
        running = 0
        total = 0
        for c in containers:
            total += 1
            state = str(c.get("State") or "").lower()
            if state != "running":
                continue
            running += 1
            cname = c.get("Names") or c.get("Name") or ""
            if isinstance(cname, list):
                cname = cname[0] if cname else ""
            cname = str(cname).lstrip("/")
            image = str(c.get("Image") or "")
            ports_raw = c.get("Ports")
            if isinstance(ports_raw, list):
                for p in ports_raw:
                    if isinstance(p, dict):
                        proto = str(p.get("protocol") or p.get("Protocol") or "tcp").lower()
                        if proto != "tcp":
                            continue
                        hp = p.get("host_port") or p.get("HostPort")
                        cp = p.get("container_port") or p.get("ContainerPort")
                        try:
                            hpi = int(hp)
                        except (TypeError, ValueError):
                            continue
                        if 1 <= hpi <= 65535:
                            port_map.setdefault(hpi, {"name": cname, "image": image, "container_port": str(cp or "")})
                    else:
                        _parse_port_label(str(p), cname, image, port_map)
            elif isinstance(ports_raw, str):
                for part in ports_raw.split(","):
                    _parse_port_label(part.strip(), cname, image, port_map)

        with self._lock:
            self._container_cache[dev_id] = (now, port_map, running, total)
        return port_map, running, total

    # --- Tailscale services (svc:* records and CapMap) ---

    @staticmethod
    def _parse_service_ports(ports_raw: Any) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not isinstance(ports_raw, list):
            ports_raw = [ports_raw] if ports_raw else []
        for p in ports_raw:
            if isinstance(p, dict):
                num = p.get("Port") or p.get("port")
                proto = str(p.get("Protocol") or p.get("protocol") or "tcp").lower()
                try:
                    num_i = int(num)
                except (TypeError, ValueError):
                    continue
            else:
                text = str(p).strip().lower()
                proto = "tcp"
                num_s = text
                if ":" in text:
                    proto, num_s = text.split(":", 1)
                elif "/" in text:
                    num_s, proto = text.split("/", 1)
                if not num_s.isdigit():
                    continue
                num_i = int(num_s)
            if 1 <= num_i <= 65535 and {"port": num_i, "protocol": proto or "tcp"} not in out:
                out.append({"port": num_i, "protocol": proto or "tcp"})
        return out

    def _probe_services(self, raw: dict[str, Any], devices: dict[str, dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Find Tailscale services from node CapMaps and probe each one."""
        suffix = str(raw.get("MagicDNSSuffix") or "").strip().strip(".").lower()
        extra_names: list[str] = []
        for rec in raw.get("ExtraRecords") or []:
            if isinstance(rec, dict):
                name = str(rec.get("Name") or "").strip().rstrip(".").lower()
                if name:
                    extra_names.append(name)

        nodes: list[tuple[dict[str, Any], bool]] = []
        self_node = raw.get("Self")
        if isinstance(self_node, dict):
            nodes.append((self_node, True))
        for peer in (raw.get("Peer") or {}).values():
            if isinstance(peer, dict):
                nodes.append((peer, False))

        found: dict[str, dict[str, Any]] = {}
        for node, is_self in nodes:
            capmap = node.get("CapMap")
            if not isinstance(capmap, dict):
                continue
            dns = _clean_dns(node.get("DNSName", ""))
            host = str(node.get("HostName") or _short_name(dns, ""))
            node_dev = None
            for dev in devices.values():
                if bool(dev.get("is_self")) != is_self:
                    continue
                if str(dev.get("short_name") or "").lower() == host.lower() or str(dev.get("dns_name") or "").lower() == dns.lower():
                    node_dev = dev
                    break
            for cap_key, cap_val in capmap.items():
                if not str(cap_key).startswith("services/"):
                    continue
                items = cap_val if isinstance(cap_val, list) else [cap_val]
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    svc_name = str(item.get("Name") or "")
                    if ":" in svc_name:
                        short = svc_name.split(":", 1)[1].strip()
                    else:
                        short = str(cap_key).split("/", 1)[1].strip()
                    if not short:
                        continue
                    addrs = [str(a) for a in (item.get("Addrs") or []) if a]
                    ipv4 = next((a for a in addrs if "." in a and ":" not in a), addrs[0] if addrs else "")
                    ports = self._parse_service_ports(item.get("Ports"))
                    fqdn = next((n for n in extra_names if n.split(".")[0] == short.lower()), "")
                    if not fqdn and suffix:
                        fqdn = f"{short.lower()}.{suffix}"
                    if not fqdn:
                        fqdn = short.lower()
                    entry = found.setdefault(fqdn, {
                        "fqdn": fqdn,
                        "svc_name": svc_name or f"svc:{short}",
                        "short": short,
                        "ips": [],
                        "ports": [],
                        "ip": ipv4,
                        "device_id": (node_dev or {}).get("id", ""),
                        "device_name": (node_dev or {}).get("name") or host,
                    })
                    for a in addrs:
                        if a not in entry["ips"]:
                            entry["ips"].append(a)
                    for p in ports:
                        if p not in entry["ports"]:
                            entry["ports"].append(p)
                    if not entry.get("ip") and ipv4:
                        entry["ip"] = ipv4
                    if not entry.get("device_id") and node_dev:
                        entry["device_id"] = node_dev.get("id", "")
                        entry["device_name"] = node_dev.get("name") or host

        if not found:
            return [], []

        overrides = self.store.get_config().get("app_overrides") or {}
        entries = list(found.values())

        def _probe_one(entry: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
            ip = str(entry.get("ip") or "")
            if not ip:
                return entry, None
            ports = [p["port"] for p in entry["ports"] if p.get("protocol", "tcp") == "tcp"] or [p["port"] for p in entry["ports"]]
            if not ports:
                ports = [443]
            port = next((p for p in ports if p in (443, 80, 8443, 8080, 8000, 3000, 2283)), ports[0])
            started = time.monotonic()
            res = self._probe_http(ip, port, entry["fqdn"], prefer_https=True)
            latency = int((time.monotonic() - started) * 1000)
            scheme = ""
            code: Any = "open"
            title = ""
            server = ""
            healthy = True
            online = False
            http = False
            url = ""
            if res is not None:
                online = True
                http = True
                scheme = str(res["scheme"])
                code = int(res["status"])
                healthy = code < 500
                headers = res.get("headers") or {}
                server = str(headers.get("server") or "")
                body = res.get("body") or b""
                ctype = str(headers.get("content-type") or "").lower()
                if body and (not ctype or any(t in ctype for t in ("html", "xml", "text"))):
                    text = body.decode("utf-8", errors="replace")
                    m = TITLE_RE.search(text)
                    if m:
                        title = WHITESPACE_RE.sub(" ", TAG_RE.sub("", m.group(1))).strip()[:120]
                default_port = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
                url = f"{scheme}://{entry['fqdn']}{'' if default_port else ':' + str(port)}"
            else:
                tcp_ms = _tcp_connect(ip, port, 1.4)
                if tcp_ms is None:
                    return entry, None
                online = True
                latency = tcp_ms
                scheme = "tcp"

            name, category = _classify(port, title, server)
            if name.startswith("Port ") or name in ("Web App", "HTTP", "HTTPS"):
                c_name, c_cat = _detect_app_category(entry["short"], "", port)
                if c_name != "Unknown":
                    name, category = c_name, c_cat
                elif entry["short"]:
                    name = entry["short"][0].upper() + entry["short"][1:]
                    if category in ("Unknown", ""):
                        category = "service"

            service = {
                "fqdn": entry["fqdn"],
                "name": name,
                "svc_name": entry["svc_name"],
                "hostname": entry["short"],
                "device_id": entry.get("device_id", ""),
                "device_name": entry.get("device_name", ""),
                "endpoint": ip,
                "ips": entry["ips"],
                "ports": entry["ports"],
                "port": port,
                "url": url,
                "scheme": scheme,
                "status_code": code,
                "status": code,
                "title": title,
                "server": server,
                "online": online,
                "healthy": healthy,
                "latency_ms": latency,
                "category": category,
                "history": [],
            }
            app_key = f"svc:{entry['short']}:{port}"
            ov = overrides.get(app_key) or {}
            app = {
                "key": app_key,
                "device_id": entry.get("device_id") or f"svc:{entry['short']}",
                "device_name": entry.get("device_name") or entry["fqdn"],
                "device_ip": ip,
                "dns_name": entry["fqdn"],
                "port": port,
                "name": ov.get("name") or name,
                "category": ov.get("category") or category,
                "url": ov.get("url") or url,
                "scheme": scheme,
                "status": code,
                "http": http,
                "title": title,
                "server": server,
                "container_name": "",
                "latency_ms": latency,
                "healthy": healthy,
                "hidden": bool(ov.get("hidden", False)),
                "tailscale_service": True,
                "history": [],
            }
            return service, app

        def _probe_safe(entry: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
            try:
                return _probe_one(entry)
            except Exception:
                return entry, None

        services: list[dict[str, Any]] = []
        service_apps: list[dict[str, Any]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            for service, app in ex.map(_probe_safe, entries):
                services.append(service)
                if app is not None:
                    service_apps.append(app)

        with self._lock:
            for app in service_apps:
                hist = self._latency_history.setdefault(app["key"], [])
                hist.append({"ts": time.time(), "ms": app.get("latency_ms") or 0, "ok": bool(app.get("healthy"))})
                if len(hist) > 20:
                    del hist[:-20]
                app["history"] = list(hist)
            for svc in services:
                hist = self._latency_history.setdefault(f"svc:{svc['fqdn']}", [])
                hist.append({"ts": time.time(), "ms": svc.get("latency_ms") or 0, "ok": bool(svc.get("healthy"))})
                if len(hist) > 20:
                    del hist[:-20]
                svc["history"] = list(hist)

        services.sort(key=lambda s: s["fqdn"])
        return services, service_apps

    # --- Snapshot accessors ---

    def get_snapshot(self) -> dict[str, Any]:
        with self._lock:
            devices_list = sorted(
                self.devices.values(),
                key=lambda d: (0 if d["is_self"] else 1, 0 if d["online"] else 1, d["name"].lower()),
            )
            all_apps: list[dict[str, Any]] = []
            for d in devices_list:
                for a in d.get("apps", []):
                    if not a.get("hidden"):
                        all_apps.append(a)
            for a in self.service_apps:
                if not a.get("hidden"):
                    all_apps.append(a)
            summary = {
                "devices_total": len(devices_list),
                "devices_online": sum(1 for d in devices_list if d.get("online")),
                "apps_total": len(all_apps),
                "apps_healthy": sum(1 for a in all_apps if a.get("healthy")),
                "services_total": len(self.services),
                "containers_running": sum(int(d.get("containers_running") or 0) for d in devices_list),
                "containers_total": sum(int(d.get("containers_total") or 0) for d in devices_list),
            }
            return {
                "tailnet": self.tailnet_info,
                "devices": devices_list,
                "apps": all_apps,
                "services": list(self.services),
                "excluded": list(self.excluded_devices),
                "summary": summary,
                "last_tailnet_scan": self.last_tailnet_scan,
                "last_port_scan": self.last_port_scan,
                "last_error": self.last_error,
                "scanning": self.scanning,
            }

    def get_device(self, device_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self.devices.get(device_id)

    def get_all_devices(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self.devices.values())


def _is_excluded_device(peer: dict[str, Any], owner_email: str, user_map: dict[str, Any], cfg: dict[str, Any]) -> bool:
    host = (peer.get("HostName") or "").lower()
    os_name = (peer.get("OS") or "").lower()
    os_match = any(ptn.lower() in host or ptn.lower() == os_name for ptn in cfg.get("exclude_os", ["ios"]))
    pattern_match = any(
        ptn in host or ptn in _clean_dns(peer.get("DNSName", "")).lower()
        for ptn in cfg.get("exclude_patterns", ["iphone"])
    )
    return os_match or pattern_match
