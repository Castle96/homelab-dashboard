"""Roman Command integration: mission clock, feeds, telemetry deck, and quest log.

Ported from the Borant `roman-command` service into the Homelab Command
dashboard. Uses only the Python standard library.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .config import DATA_DIR
from .proxmox_mgr import ProxmoxManager

DB_PATH = DATA_DIR / "roman.db"

LAUNCH = datetime(2026, 8, 30, 12, 26, tzinfo=timezone.utc)
MISSION_STATUS = os.getenv("ROMAN_MISSION_STATUS", "L2 / Commissioning")
FIRST_IMAGES = int(os.getenv("ROMAN_FIRST_IMAGES", "7"))
GITHUB_REPO = os.getenv("ROMAN_GITHUB_REPO", "spacetelescope/roman_datamodels")
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")
ADMIN_TOKEN = os.getenv("ROMAN_COMMAND_ADMIN_TOKEN")
REFRESH_INTERVAL = int(os.getenv("ROMAN_REFRESH_INTERVAL", "300"))

QUESTS = [
    {
        "id": 1,
        "title": "FIRST LIGHT",
        "subtitle": "Deploy the command board",
        "description": "Roman Command is online. Mark the campaign start and claim the first XP.",
        "xp": 100,
        "href": "https://science.nasa.gov/mission/roman-space-telescope/",
    },
    {
        "id": 2,
        "title": "ADOPT A PIXEL",
        "subtitle": "Claim a piece of the first images",
        "description": "Browse NASA's Roman first-light gallery and adopt a pixel. Every pixel is a piece of the cosmos.",
        "xp": 150,
        "href": "https://science.nasa.gov/mission/roman-space-telescope/",
    },
    {
        "id": 3,
        "title": "THE IMAGE FORGE",
        "subtitle": "Simulate a WFI frame",
        "description": "Run the Roman WFI image simulation notebook and recover a source from synthetic data.",
        "xp": 200,
        "href": "https://roman-docs.stsci.edu/simulation-tools/roman-i-sim-the-roman-image-simulator/overview-of-roman-i-sim",
    },
    {
        "id": 4,
        "title": "THE CORONAGRAPH",
        "subtitle": "Measure a contrast curve",
        "description": "Use the CGI observing-mode documentation to sketch a starlight-suppression curve.",
        "xp": 200,
        "href": "https://roman-docs.ipac.caltech.edu/roman-instruments/roman-coronagraph-instrument/coronagraph-observing-modes",
    },
    {
        "id": 5,
        "title": "THE SCHEDULER",
        "subtitle": "Run an exposure-time calculation",
        "description": "Open the Roman WFI ETC and calculate an exposure time for a target of interest.",
        "xp": 150,
        "href": "https://roman.etc.stsci.edu/",
    },
    {
        "id": 6,
        "title": "THE ARCHIVIST",
        "subtitle": "Read one Roman paper",
        "description": "Pick a paper from the arXiv feed and write a one-paragraph note in your logbook.",
        "xp": 100,
        "href": "",
    },
    {
        "id": 7,
        "title": "TELEMETRY DECK",
        "subtitle": "Bring a sensor node online",
        "description": "Post the first ESP32 telemetry packet (DHT11 + HC-SR04 tank level) to Homelab Command.",
        "xp": 150,
        "href": "/roman",
    },
]


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _fnum(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class Cache:
    def __init__(self) -> None:
        self.data: Any = None
        self.ts = 0.0
        self.lock = threading.Lock()

    def fresh(self, max_age: float) -> Any:
        with self.lock:
            if self.data is not None and (time.time() - self.ts) < max_age:
                return self.data
        return None

    def set(self, value: Any) -> None:
        with self.lock:
            self.data = value
            self.ts = time.time()

    def age(self) -> float | None:
        with self.lock:
            if self.data is None:
                return None
            return max(0.0, time.time() - self.ts)


class RomanManager:
    """Roman Space Telescope mission page inside Homelab Command."""

    def __init__(
        self,
        proxmox: ProxmoxManager,
        get_devices: Callable[[], list[dict[str, Any]]],
    ) -> None:
        self.proxmox = proxmox
        self.get_devices = get_devices
        self.arxiv_cache = Cache()
        self.repo_cache = Cache()
        self.px_cache = Cache()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.init_db()

    # --- Mission clock ---
    def mission_status(self) -> dict[str, Any]:
        current = now_utc()
        delta = current - LAUNCH
        total_seconds = int(delta.total_seconds())
        sign = 1
        if total_seconds < 0:
            sign = -1
            total_seconds = abs(total_seconds)
        days = total_seconds // 86400
        hours = (total_seconds % 86400) // 3600
        minutes = (total_seconds % 3600) // 60
        prefix = "T+" if sign >= 0 else "T-"
        return {
            "launch": LAUNCH.isoformat(),
            "now": current.isoformat(),
            "days": days if sign >= 0 else -days,
            "hours": hours,
            "minutes": minutes,
            "text": f"{prefix}{days}d {hours}h {minutes}m",
            "mission_status": MISSION_STATUS,
            "first_images": FIRST_IMAGES,
        }

    # --- External feeds ---
    def fetch_arxiv(self) -> dict[str, Any]:
        cached = self.arxiv_cache.fresh(600)
        if cached is not None:
            return cached
        try:
            params = urllib.parse.urlencode(
                {
                    "search_query": 'all:"Nancy Grace Roman" OR all:"Roman Space Telescope"',
                    "start": 0,
                    "max_results": 6,
                    "sortBy": "submittedDate",
                    "sortOrder": "descending",
                }
            )
            req = urllib.request.Request(
                f"https://export.arxiv.org/api/query?{params}",
                headers={"User-Agent": "HomelabDashboard-Roman/1.0"},
            )
            with urllib.request.urlopen(req, timeout=12) as resp:
                content = resp.read()
            root = ET.fromstring(content)
            ns = {"atom": "http://www.w3.org/2005/Atom"}
            os_ns = {"opensearch": "http://a9.com/-/spec/opensearch/1.1/"}
            entries: list[dict[str, Any]] = []
            for entry in root.findall("atom:entry", ns):
                title = " ".join((entry.findtext("atom:title", default="", namespaces=ns) or "").split())
                summary = " ".join((entry.findtext("atom:summary", default="", namespaces=ns) or "").split())
                link = entry.find("atom:link[@rel='alternate']", ns)
                entries.append(
                    {
                        "title": title,
                        "summary": summary,
                        "link": link.get("href") if link is not None else "",
                        "id": entry.findtext("atom:id", default="", namespaces=ns),
                        "published": entry.findtext("atom:published", default="", namespaces=ns),
                        "authors": [
                            a.findtext("atom:name", default="", namespaces=ns)
                            for a in entry.findall("atom:author", ns)
                        ],
                    }
                )
            payload = {
                "entries": entries,
                "total": int(root.findtext("opensearch:totalResults", default="0", namespaces=os_ns) or 0),
                "fetched": iso(now_utc()),
                "source": "arxiv.org",
            }
            self.arxiv_cache.set(payload)
            return payload
        except Exception as exc:  # noqa: BLE001 - dashboard degrades gracefully
            if self.arxiv_cache.data is not None:
                stale = dict(self.arxiv_cache.data)
                stale["error"] = str(exc)
                stale["stale"] = True
                return stale
            payload = {"entries": [], "total": 0, "fetched": None, "source": "arxiv.org", "error": str(exc)}
            return payload

    def fetch_github(self) -> dict[str, Any]:
        cached = self.repo_cache.fresh(3600)
        if cached is not None:
            return cached
        try:
            headers = {
                "Accept": "application/vnd.github+json",
                "User-Agent": "HomelabDashboard-Roman/1.0",
            }
            if GITHUB_TOKEN:
                headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
            req = urllib.request.Request(
                f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest", headers=headers
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            payload = {
                "tag": data.get("tag_name"),
                "name": data.get("name"),
                "published": data.get("published_at"),
                "url": data.get("html_url"),
                "fetched": iso(now_utc()),
                "source": "github",
            }
            self.repo_cache.set(payload)
            return payload
        except Exception as exc:  # noqa: BLE001
            if self.repo_cache.data is not None:
                stale = dict(self.repo_cache.data)
                stale["error"] = str(exc)
                stale["stale"] = True
                return stale
            return {"error": str(exc), "source": "github", "url": f"https://github.com/{GITHUB_REPO}"}

    def fetch_proxmox(self) -> dict[str, Any]:
        cached = self.px_cache.fresh(120)
        if cached is not None:
            return cached
        try:
            devices = self.get_devices()
            carl = next(
                (
                    d
                    for d in devices
                    if str(d.get("short_name") or d.get("name") or "").lower() == "carl"
                    or d.get("pve_configured")
                ),
                None,
            )
            if not carl:
                raise RuntimeError("carl is not in the tailnet")
            ov = self.proxmox.get_overview(carl)
            if not ov.get("ok"):
                raise RuntimeError(str(ov.get("error") or "Proxmox API unavailable"))
            node = (ov.get("nodes") or [{}])[0]
            guests: list[dict[str, Any]] = []
            for g in ov.get("guests") or []:
                guests.append(
                    {
                        "type": g.get("type"),
                        "vmid": g.get("vmid"),
                        "name": g.get("name"),
                        "status": g.get("status"),
                    }
                )
            payload = {
                "source": "proxmox-api",
                "node": {
                    "name": node.get("node") or "carl",
                    "status": node.get("status") or "unknown",
                    "cpu": float(node.get("cpu_pct") or 0) / 100.0,
                    "maxcpu": node.get("maxcpu"),
                    "mem": int(node.get("mem_used") or 0),
                    "maxmem": int(node.get("mem_total") or 0),
                    "disk": 0,
                    "maxdisk": 0,
                    "uptime": int(node.get("uptime_seconds") or 0),
                },
                "guests": guests,
                "fetched": iso(now_utc()),
            }
            self.px_cache.set(payload)
            return payload
        except Exception as exc:  # noqa: BLE001
            if self.px_cache.data is not None:
                stale = dict(self.px_cache.data)
                stale["error"] = str(exc)
                stale["stale"] = True
                return stale
            return {"source": "unavailable", "error": str(exc), "guests": []}

    # --- Database ---
    def db(self) -> sqlite3.Connection:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(DB_PATH, timeout=10)
        con.row_factory = sqlite3.Row
        return con

    def init_db(self) -> None:
        con = self.db()
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS quests (
                id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                subtitle TEXT NOT NULL,
                description TEXT NOT NULL,
                xp INTEGER NOT NULL,
                href TEXT NOT NULL DEFAULT '',
                completed INTEGER NOT NULL DEFAULT 0,
                completed_at TEXT
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS telemetry (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                received_at TEXT NOT NULL,
                node TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'tank_level',
                temp_c REAL,
                humidity_pct REAL,
                dew_point_c REAL,
                distance_cm REAL,
                level_pct REAL,
                status TEXT NOT NULL DEFAULT 'unknown',
                device_ts REAL,
                raw_json TEXT NOT NULL
            )
            """
        )
        con.execute("CREATE INDEX IF NOT EXISTS idx_telemetry_node_time ON telemetry(node, id DESC)")
        for quest in QUESTS:
            con.execute(
                """
                INSERT INTO quests (id, title, subtitle, description, xp, href)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = excluded.title,
                    subtitle = excluded.subtitle,
                    description = excluded.description,
                    xp = excluded.xp,
                    href = excluded.href
                """,
                (
                    quest["id"],
                    quest["title"],
                    quest["subtitle"],
                    quest["description"],
                    quest["xp"],
                    quest["href"],
                ),
            )
        defined = ",".join("?" for _ in QUESTS)
        ids = [q["id"] for q in QUESTS]
        con.execute(f"DELETE FROM quests WHERE id NOT IN ({defined})", ids)
        con.commit()
        con.close()

    def list_quests(self) -> list[dict[str, Any]]:
        con = self.db()
        rows = con.execute("SELECT * FROM quests ORDER BY id").fetchall()
        con.close()
        return [
            {
                "id": row["id"],
                "title": row["title"],
                "subtitle": row["subtitle"],
                "description": row["description"],
                "xp": row["xp"],
                "href": row["href"],
                "completed": bool(row["completed"]),
                "completed_at": row["completed_at"],
            }
            for row in rows
        ]

    def complete_quest(self, quest_id: int) -> bool:
        con = self.db()
        cur = con.execute(
            "UPDATE quests SET completed = 1, completed_at = ? WHERE id = ? AND completed = 0",
            (iso(now_utc()), quest_id),
        )
        con.commit()
        con.close()
        return cur.rowcount > 0

    def uncomplete_quest(self, quest_id: int) -> bool:
        con = self.db()
        cur = con.execute(
            "UPDATE quests SET completed = 0, completed_at = NULL WHERE id = ? AND completed = 1",
            (quest_id,),
        )
        con.commit()
        con.close()
        return cur.rowcount > 0

    def reset_quests(self) -> int:
        con = self.db()
        cur = con.execute("UPDATE quests SET completed = 0, completed_at = NULL WHERE completed = 1")
        con.commit()
        con.close()
        return cur.rowcount

    # --- Telemetry ---
    def _evaluate_telemetry(self, payload: dict[str, Any], previous: dict[str, Any] | None) -> tuple[str, list[str]]:
        reasons: list[str] = []
        status = "nominal"
        temp = _fnum(payload.get("temp_c"))
        hum = _fnum(payload.get("humidity_pct"))
        dist = _fnum(payload.get("distance_cm"))
        level = _fnum(payload.get("level_pct"))
        errors = payload.get("sensor_errors") or []
        if errors:
            status = "warning"
            reasons.append("sensor_error")
        if temp is None or hum is None or dist is None or level is None:
            if status == "nominal":
                status = "warning"
            reasons.append("missing_reading")
        if temp is not None and (temp < 15 or temp > 35):
            status = "warning"
            reasons.append("temp_out_of_range")
        if hum is not None and (hum < 15 or hum > 75):
            status = "warning"
            reasons.append("humidity_out_of_range")
        if dist is not None and (dist < 2 or dist > 400):
            status = "warning"
            reasons.append("distance_out_of_range")
        if level is not None and (level <= 5 or level >= 98):
            status = "warning"
            reasons.append("tank_level_limit")
        if previous:
            prev_temp = _fnum(previous.get("temp_c"))
            prev_hum = _fnum(previous.get("humidity_pct"))
            prev_level = _fnum(previous.get("level_pct"))
            if temp is not None and prev_temp is not None and abs(temp - prev_temp) >= 3:
                status = "anomaly"
                reasons.append("temp_jump")
            if hum is not None and prev_hum is not None and abs(hum - prev_hum) >= 12:
                status = "anomaly"
                reasons.append("humidity_jump")
            if level is not None and prev_level is not None and abs(level - prev_level) >= 15:
                status = "anomaly"
                reasons.append("level_jump")
        return status, reasons

    @staticmethod
    def _telemetry_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "received_at": row["received_at"],
            "node": row["node"],
            "mode": row["mode"],
            "temp_c": row["temp_c"],
            "humidity_pct": row["humidity_pct"],
            "dew_point_c": row["dew_point_c"],
            "distance_cm": row["distance_cm"],
            "level_pct": row["level_pct"],
            "status": row["status"],
            "device_ts": row["device_ts"],
        }

    def latest_telemetry(self, node: str | None = None) -> dict[str, Any] | None:
        con = self.db()
        if node:
            row = con.execute("SELECT * FROM telemetry WHERE node = ? ORDER BY id DESC LIMIT 1", (node,)).fetchone()
        else:
            row = con.execute("SELECT * FROM telemetry ORDER BY id DESC LIMIT 1").fetchone()
        con.close()
        return self._telemetry_row(row) if row else None

    def telemetry_history(self, node: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 200))
        con = self.db()
        if node:
            rows = con.execute(
                "SELECT * FROM telemetry WHERE node = ? ORDER BY id DESC LIMIT ?", (node, limit)
            ).fetchall()
        else:
            rows = con.execute("SELECT * FROM telemetry ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        con.close()
        return [self._telemetry_row(r) for r in rows]

    def telemetry_payload(self, node: str | None = None) -> dict[str, Any]:
        latest = self.latest_telemetry(node=node)
        history = self.telemetry_history(node=node, limit=20)
        chrono = list(reversed(history))
        return {
            "latest": latest,
            "history": chrono,
            "count": len(chrono),
            "node": node or (latest["node"] if latest else None),
        }

    def record_telemetry(self, payload: dict[str, Any]) -> dict[str, Any]:
        node = str(payload.get("node") or "tank-sim-1").strip()[:64] or "tank-sim-1"
        mode = str(payload.get("mode") or "tank_level").strip()[:64] or "tank_level"
        prev = self.latest_telemetry(node=node)
        status, reasons = self._evaluate_telemetry(payload, prev)
        if payload.get("status") in {"nominal", "warning", "anomaly"} and status != "anomaly":
            status = str(payload["status"])
        received_at = iso(now_utc())
        temp = _fnum(payload.get("temp_c"))
        hum = _fnum(payload.get("humidity_pct"))
        dew = _fnum(payload.get("dew_point_c"))
        if dew is None and temp is not None and hum is not None:
            dew = round(temp - ((100.0 - hum) / 5.0), 1)
        row = {
            "received_at": received_at,
            "node": node,
            "mode": mode,
            "temp_c": temp,
            "humidity_pct": hum,
            "dew_point_c": dew,
            "distance_cm": _fnum(payload.get("distance_cm")),
            "level_pct": _fnum(payload.get("level_pct")),
            "status": status,
            "device_ts": _fnum(payload.get("ts")),
            "raw_json": json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
        }
        con = self.db()
        cur = con.execute(
            """
            INSERT INTO telemetry (received_at, node, mode, temp_c, humidity_pct, dew_point_c, distance_cm, level_pct, status, device_ts, raw_json)
            VALUES (:received_at, :node, :mode, :temp_c, :humidity_pct, :dew_point_c, :distance_cm, :level_pct, :status, :device_ts, :raw_json)
            """,
            row,
        )
        con.execute(
            "UPDATE quests SET completed = 1, completed_at = ? WHERE id = 7 AND completed = 0",
            (received_at,),
        )
        con.commit()
        con.close()
        saved = self.latest_telemetry(node=node) or {"id": cur.lastrowid, **row}
        saved["reasons"] = reasons
        return saved

    def progress(self) -> dict[str, Any]:
        quests = self.list_quests()
        done_xp = sum(q["xp"] for q in quests if q["completed"])
        total_xp = sum(q["xp"] for q in quests) or 1
        level = 1 + done_xp // 300
        xp_in_level = done_xp % 300
        xp_to_next = 0 if done_xp >= total_xp else (300 - xp_in_level)
        pct = 100.0 if done_xp >= total_xp else (xp_in_level / 300) * 100
        return {
            "completed_xp": done_xp,
            "total_xp": total_xp,
            "level": level,
            "xp_in_level": xp_in_level,
            "xp_to_next": xp_to_next,
            "xp_pct": round(pct, 2),
            "quests_done": sum(1 for q in quests if q["completed"]),
            "quests_total": len(quests),
        }

    def status_payload(self) -> dict[str, Any]:
        return {
            "mission": self.mission_status(),
            "arxiv": self.fetch_arxiv(),
            "repo": self.fetch_github(),
            "proxmox": self.fetch_proxmox(),
            "telemetry": self.telemetry_payload(),
            "now": iso(now_utc()),
        }

    def api_status(self) -> dict[str, Any]:
        return {
            **self.status_payload(),
            "quests": self.list_quests(),
            "progress": self.progress(),
            "github_repo": GITHUB_REPO,
        }

    def healthz(self) -> dict[str, Any]:
        return {
            "ok": True,
            "time": iso(now_utc()),
            "caches": {
                "arxiv_age_s": self.arxiv_cache.age(),
                "repo_age_s": self.repo_cache.age(),
                "proxmox_age_s": self.px_cache.age(),
            },
        }

    def refresh_all(self) -> None:
        self.fetch_arxiv()
        self.fetch_github()
        self.fetch_proxmox()

    def _refresher(self) -> None:
        while not self._stop.is_set():
            try:
                self.refresh_all()
            except Exception:
                pass
            self._stop.wait(REFRESH_INTERVAL)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._refresher, daemon=True, name="roman-refresh")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
