"""Life management for Homelab Command.

Ported from the Lifetime project (Castle96/lifetime): household chores,
rooms, members, XP/levels/streaks, coins, rewards, achievements, skill tree,
pets, vehicle maintenance, errands, and a weekly digest. Uses only the Python
standard library with a local SQLite database.
"""

from __future__ import annotations

import json
import math
import sqlite3
import threading
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from .config import DATA_DIR

DB_PATH = DATA_DIR / "life.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL DEFAULT 'member',
    xp_total INTEGER NOT NULL DEFAULT 0,
    level INTEGER NOT NULL DEFAULT 1,
    skill_points INTEGER NOT NULL DEFAULT 1,
    current_streak INTEGER NOT NULL DEFAULT 0,
    longest_streak INTEGER NOT NULL DEFAULT 0,
    last_active_on TEXT,
    bonus_xp INTEGER NOT NULL DEFAULT 0,
    bonus_coins INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS rooms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL UNIQUE,
    label TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS chores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    emoji TEXT NOT NULL DEFAULT '🧹',
    color TEXT NOT NULL DEFAULT '#2ea44f',
    category TEXT NOT NULL DEFAULT 'household',
    room TEXT NOT NULL DEFAULT '',
    weight INTEGER NOT NULL DEFAULT 1,
    sort_order INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS assignments (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    chore_id INTEGER NOT NULL REFERENCES chores(id) ON DELETE CASCADE,
    PRIMARY KEY (user_id, chore_id)
);
CREATE TABLE IF NOT EXISTS completions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    chore_id INTEGER NOT NULL REFERENCES chores(id) ON DELETE CASCADE,
    completed_on TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_life_completions_user_date ON completions(user_id, completed_on);
CREATE TABLE IF NOT EXISTS achievements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    emoji TEXT NOT NULL DEFAULT '🏅',
    category TEXT NOT NULL DEFAULT 'general',
    threshold INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS user_achievements (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    achievement_id INTEGER NOT NULL REFERENCES achievements(id) ON DELETE CASCADE,
    unlocked_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (user_id, achievement_id)
);
CREATE TABLE IF NOT EXISTS skills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    branch TEXT NOT NULL,
    tier INTEGER NOT NULL DEFAULT 1,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    emoji TEXT NOT NULL DEFAULT '⭐',
    cost INTEGER NOT NULL DEFAULT 1,
    effect_type TEXT NOT NULL DEFAULT 'none',
    effect_value REAL NOT NULL DEFAULT 0,
    parent_id INTEGER REFERENCES skills(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS user_skills (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    skill_id INTEGER NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
    unlocked_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (user_id, skill_id)
);
CREATE TABLE IF NOT EXISTS rewards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    emoji TEXT NOT NULL DEFAULT '🎁',
    cost INTEGER NOT NULL DEFAULT 10,
    sort_order INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS redemptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    reward_id INTEGER NOT NULL REFERENCES rewards(id) ON DELETE CASCADE,
    cost INTEGER NOT NULL,
    redeemed_on TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'approved',
    resolved_by INTEGER,
    resolved_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS pets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    emoji TEXT NOT NULL DEFAULT '🐾',
    pet_type TEXT NOT NULL DEFAULT 'pet',
    breed TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    vet_name TEXT NOT NULL DEFAULT '',
    next_vet_date TEXT,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS pet_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pet_id INTEGER NOT NULL REFERENCES pets(id) ON DELETE CASCADE,
    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    event_type TEXT NOT NULL DEFAULT 'note',
    note TEXT NOT NULL DEFAULT '',
    event_on TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS vehicles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    vehicle_type TEXT NOT NULL DEFAULT 'car',
    emoji TEXT NOT NULL DEFAULT '🚗',
    make TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    year INTEGER,
    plate TEXT NOT NULL DEFAULT '',
    odometer INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    is_electric INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS vehicle_services (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id INTEGER NOT NULL REFERENCES vehicles(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    emoji TEXT NOT NULL DEFAULT '🔧',
    interval_miles INTEGER,
    interval_days INTEGER,
    last_done_on TEXT,
    last_done_miles INTEGER,
    is_active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS vehicle_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id INTEGER NOT NULL REFERENCES vehicles(id) ON DELETE CASCADE,
    service_id INTEGER REFERENCES vehicle_services(id) ON DELETE SET NULL,
    event_type TEXT NOT NULL DEFAULT 'service',
    event_on TEXT NOT NULL,
    odometer INTEGER,
    cost REAL NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS errands (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL DEFAULT 'Errand',
    emoji TEXT NOT NULL DEFAULT '🛒',
    quantity INTEGER NOT NULL DEFAULT 1,
    assignee TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    due_on TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS household_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    event_on TEXT NOT NULL,
    event_type TEXT NOT NULL DEFAULT 'event',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS digests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    week_start TEXT NOT NULL,
    week_end TEXT NOT NULL,
    data_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

SEED_ROOMS = [
    ("kitchen", "Kitchen"), ("bathroom", "Bathroom"), ("bedroom", "Bedroom"),
    ("living_room", "Living Room"), ("laundry", "Laundry"), ("pets", "Pets"),
    ("outside", "Outside"),
]

SEED_CHORES = [
    ("Wash the dishes", "🍽️", "#0ea5e9", "kitchen", "kitchen", 2),
    ("Wipe kitchen counters", "🍋", "#f59e0b", "kitchen", "kitchen", 1),
    ("Take out trash", "🗑️", "#22c55e", "household", "kitchen", 1),
    ("Sweep and mop kitchen", "🧹", "#f59e0b", "sanitation", "kitchen", 2),
    ("Clean the bathroom", "🪥", "#38bdf8", "sanitation", "bathroom", 2),
    ("Do the laundry", "👕", "#7c3aed", "laundry", "laundry", 2),
    ("Fold and put away", "🧺", "#7c3aed", "laundry", "laundry", 1),
    ("Make the bed", "🛏️", "#f472b6", "household", "bedroom", 1),
    ("Tidy the living room", "🛋️", "#fb923c", "household", "living_room", 1),
    ("Vacuum the house", "🧹", "#f59e0b", "sanitation", "living_room", 2),
    ("Feed the pets", "🐾", "#f472b6", "pets", "pets", 1),
    ("Walk the dog", "🐕", "#fb923c", "pets", "pets", 2),
    ("Water the plants", "🪴", "#22c55e", "household", "living_room", 1),
    ("Check the mail", "📬", "#94a3b8", "errands", "outside", 1),
]

SEED_ACHIEVEMENTS = [
    ("first_chore", "First Steps", "Complete your first chore", "🌱", "general", 1),
    ("chores_10", "Getting Started", "Complete 10 chores", "🔟", "general", 10),
    ("chores_100", "Century", "Complete 100 chores total", "💯", "general", 100),
    ("streak_7", "Week Warrior", "Reach a 7-day streak", "🔥", "streak", 7),
    ("streak_30", "Month of Might", "Reach a 30-day streak", "⚡", "streak", 30),
    ("perfect_5", "Perfectionist", "Complete all chores on 5 different days", "✨", "perfect", 5),
    ("perfect_10", "Flawless", "Complete all chores on 10 different days", "🏆", "perfect", 10),
]

SEED_SKILLS = [
    ("kitchen", 1, "Sink Sentinel", "Master the kitchen basics", "🍽️", 1, "none", 0, 0),
    ("sanitation", 1, "Fresh Start", "Master the cleaning basics", "🧼", 1, "none", 0, 0),
    ("household", 1, "Homebody", "Master the household basics", "🏠", 1, "none", 0, 0),
    ("laundry", 1, "Folded!", "Master the basics of laundry", "🧺", 1, "none", 0, 0),
    ("pets", 1, "Critter Caregiver", "Master the pet basics", "🐾", 1, "none", 0, 0),
    ("kitchen", 2, "Dish Fairy", "Double XP from kitchen chores", "🍝", 2, "double_xp", 2, 1),
    ("sanitation", 2, "Clean Machine", "Double XP from sanitation chores", "🧹", 2, "double_xp", 2, 2),
    ("household", 2, "Roomba Buddy", "Double XP from household chores", "🤖", 2, "double_xp", 2, 3),
    ("laundry", 2, "Double Fold", "Double XP from laundry chores", "👕", 2, "double_xp", 2, 4),
    ("pets", 2, "Animal Whisperer", "Double XP from pet chores", "🐶", 2, "double_xp", 2, 5),
    ("kitchen", 3, "Perfectionist", "Perfect-day bonus becomes +50 XP", "✨", 3, "perfect_bonus", 50, 6),
    ("sanitation", 3, "Streak Shield", "One missed day won't break your streak", "🛡️", 3, "streak_shield", 1, 7),
    ("household", 3, "Lifetime Member", "Global +50% XP on all chores", "👑", 3, "xp_multiplier", 1.5, 8),
    ("laundry", 3, "Weekend Warrior", "+50% XP on weekends", "🎉", 3, "weekend_boost", 1.5, 9),
    ("pets", 3, "Super Sitter", "Pet chores earn double coins", "🦮", 3, "double_coins", 2, 10),
]

SEED_REWARDS = [
    ("Movie night", "🎬", 50),
    ("Pick the music", "🎵", 25),
    ("Skip-a-chore pass", "🎫", 100),
    ("Sweet treat", "🍪", 30),
    ("Extra screen time", "📱", 60),
    ("Sleep in / lazy morning", "🛌", 80),
]

VEHICLE_TYPES = {
    "car": ("🚗", "Car"), "suv": ("🚙", "SUV"), "truck": ("🛻", "Truck"),
    "motorcycle": ("🏍️", "Motorcycle"), "van": ("🚐", "Van"),
    "bicycle": ("🚲", "Bicycle"), "electric": ("⚡", "Electric"), "other": ("🛞", "Other"),
}
DEFAULT_SERVICES = [
    ("Oil change", "🛢️", 5000, 180), ("Tire rotation", "🔄", 6500, None),
    ("Brake check", "🛑", 20000, None), ("Inspection", "📋", None, 365),
]
EV_SERVICES = [("Lube logger", "🧴", None, 180), ("Brake check", "🛑", None, 730), ("Inspection", "📋", None, 365)]


def _today() -> str:
    return date.today().isoformat()


def level_from_xp(xp: int) -> int:
    if xp <= 0:
        return 1
    return max(1, math.floor((1 + math.sqrt(1 + 0.08 * xp)) / 2))


def xp_for_level(level: int) -> int:
    return 50 * level * (level - 1)


class LifeManager:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.init_db()

    def db(self) -> sqlite3.Connection:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(DB_PATH, timeout=10)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys = ON")
        return con

    # --- Setup ---

    def init_db(self) -> None:
        con = self.db()
        con.executescript(SCHEMA)
        if con.execute("SELECT COUNT(*) AS c FROM rooms").fetchone()["c"] == 0:
            con.executemany(
                "INSERT INTO rooms (key, label, sort_order) VALUES (?, ?, ?)",
                [(k, label, i + 1) for i, (k, label) in enumerate(SEED_ROOMS)],
            )
        if con.execute("SELECT COUNT(*) AS c FROM chores").fetchone()["c"] == 0:
            con.executemany(
                "INSERT INTO chores (name, emoji, color, category, room, weight, sort_order) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(n, e, c, cat, r, w, i + 1) for i, (n, e, c, cat, r, w) in enumerate(SEED_CHORES)],
            )
        if con.execute("SELECT COUNT(*) AS c FROM achievements").fetchone()["c"] == 0:
            con.executemany(
                "INSERT INTO achievements (key, name, description, emoji, category, threshold) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                SEED_ACHIEVEMENTS,
            )
        if con.execute("SELECT COUNT(*) AS c FROM skills").fetchone()["c"] == 0:
            ids: dict[int, int] = {}
            for idx, (branch, tier, name, desc, emoji, cost, effect, value, parent_idx) in enumerate(SEED_SKILLS, start=1):
                parent = ids.get(parent_idx) if parent_idx else None
                cur = con.execute(
                    "INSERT INTO skills (branch, tier, name, description, emoji, cost, effect_type, effect_value, parent_id) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (branch, tier, name, desc, emoji, cost, effect, value, parent),
                )
                ids[idx] = int(cur.lastrowid or 0)
        if con.execute("SELECT COUNT(*) AS c FROM rewards").fetchone()["c"] == 0:
            con.executemany(
                "INSERT INTO rewards (name, emoji, cost, sort_order) VALUES (?, ?, ?, ?)",
                [(n, e, cost, i + 1) for i, (n, e, cost) in enumerate(SEED_REWARDS)],
            )
        con.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('redemptions_mode', 'instant')")
        con.commit()
        con.close()

    # --- Core rules ---

    def _scope_chores(self, con: sqlite3.Connection, user_id: int) -> list[sqlite3.Row]:
        assigned = con.execute(
            "SELECT c.* FROM chores c JOIN assignments a ON a.chore_id = c.id "
            "WHERE a.user_id = ? AND c.is_active = 1 ORDER BY c.sort_order, c.id",
            (user_id,),
        ).fetchall()
        if assigned:
            return assigned
        return con.execute("SELECT * FROM chores WHERE is_active = 1 ORDER BY sort_order, id").fetchall()

    def _effects(self, con: sqlite3.Connection, user_id: int) -> dict[str, list[dict[str, Any]]]:
        rows = con.execute(
            "SELECT s.effect_type, s.effect_value, s.branch FROM skills s "
            "JOIN user_skills us ON us.skill_id = s.id WHERE us.user_id = ?",
            (user_id,),
        ).fetchall()
        out: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            out.setdefault(r["effect_type"], []).append(dict(r))
        return out

    def _day_xp(self, done: set[int], weights: dict[int, int], cats: dict[int, str],
                effects: dict[str, list[dict[str, Any]]], day: date) -> int:
        if not done:
            return 0
        total = 0
        for cid in done:
            base = weights.get(cid, 1) * 10
            if any(e["branch"] == cats.get(cid) for e in effects.get("double_xp", [])):
                base *= 2
            total += base
        if day.weekday() >= 5 and effects.get("weekend_boost"):
            total *= max(e["effect_value"] for e in effects["weekend_boost"])
        if effects.get("xp_multiplier"):
            total *= max(e["effect_value"] for e in effects["xp_multiplier"])
        return round(total)

    def recompute_user(self, con: sqlite3.Connection, user_id: int) -> dict[str, Any]:
        chores = self._scope_chores(con, user_id)
        active_ids = {c["id"] for c in chores}
        weights = {c["id"]: c["weight"] for c in chores}
        cats = {c["id"]: c["category"] for c in chores}
        effects = self._effects(con, user_id)
        rows = con.execute("SELECT chore_id, completed_on FROM completions WHERE user_id = ?", (user_id,)).fetchall()
        by_day: dict[str, set[int]] = {}
        for r in rows:
            if r["chore_id"] in active_ids:
                by_day.setdefault(r["completed_on"], set()).add(r["chore_id"])
        days = sorted(by_day)
        shield = bool(effects.get("streak_shield"))
        streak = 0
        longest = 0
        shield_used = False
        prev: date | None = None
        xp = 0
        for ds in days:
            d = date.fromisoformat(ds)
            if prev is None:
                streak = 1
                shield_used = False
            elif (d - prev).days == 1:
                streak += 1
            elif (d - prev).days == 2 and shield and not shield_used:
                streak += 1
                shield_used = True
            else:
                streak = 1
                shield_used = False
            day_xp = self._day_xp(by_day[ds], weights, cats, effects, d)
            if active_ids and by_day[ds] >= active_ids:
                day_xp += 50 if effects.get("perfect_bonus") else 25
            xp += day_xp + 5 * streak
            prev = d
            longest = max(longest, streak)
        spent = con.execute(
            "SELECT COALESCE(SUM(s.cost), 0) AS c FROM skills s JOIN user_skills us ON us.skill_id = s.id WHERE us.user_id = ?",
            (user_id,),
        ).fetchone()["c"]
        bonus = con.execute("SELECT bonus_xp FROM users WHERE id = ?", (user_id,)).fetchone()
        total_xp = xp + (int(bonus["bonus_xp"]) if bonus else 0)
        level = level_from_xp(total_xp)
        stats = {
            "xp_total": total_xp,
            "level": level,
            "skill_points": max(0, level - int(spent)),
            "current_streak": streak,
            "longest_streak": longest,
            "last_active_on": days[-1] if days else None,
        }
        con.execute(
            "UPDATE users SET xp_total=:xp_total, level=:level, skill_points=:skill_points, "
            "current_streak=:current_streak, longest_streak=:longest_streak, last_active_on=:last_active_on WHERE id=:id",
            {**stats, "id": user_id},
        )
        con.commit()
        return stats

    def _coins(self, con: sqlite3.Connection, user_id: int) -> int:
        double_pets = con.execute(
            "SELECT 1 FROM skills s JOIN user_skills us ON us.skill_id = s.id "
            "WHERE us.user_id = ? AND s.effect_type = 'double_coins' LIMIT 1",
            (user_id,),
        ).fetchone()
        earned = 0
        for r in con.execute(
            "SELECT ch.category, SUM(ch.weight) AS w FROM completions co JOIN chores ch ON ch.id = co.chore_id "
            "WHERE co.user_id = ? GROUP BY ch.category",
            (user_id,),
        ):
            pts = int(r["w"])
            if double_pets and r["category"] == "pets":
                pts *= 2
            earned += pts
        spent = con.execute(
            "SELECT COALESCE(SUM(cost), 0) AS c FROM redemptions WHERE user_id = ? AND status = 'approved'",
            (user_id,),
        ).fetchone()["c"]
        bonus = con.execute("SELECT bonus_coins FROM users WHERE id = ?", (user_id,)).fetchone()
        return earned - int(spent) + (int(bonus["bonus_coins"]) if bonus else 0)

    def _totals(self, con: sqlite3.Connection, user_id: int) -> dict[str, Any]:
        all_active = {c["id"] for c in con.execute("SELECT id FROM chores WHERE is_active = 1")}
        scope_ids = {c["id"] for c in self._scope_chores(con, user_id)}
        rows = con.execute("SELECT chore_id, completed_on FROM completions WHERE user_id = ?", (user_id,)).fetchall()
        total = 0
        per_chore: dict[int, int] = {}
        by_day: dict[str, set[int]] = {}
        for r in rows:
            if r["chore_id"] not in all_active:
                continue
            total += 1
            per_chore[r["chore_id"]] = per_chore.get(r["chore_id"], 0) + 1
            by_day.setdefault(r["completed_on"], set()).add(r["chore_id"])
        perfect = sum(1 for s in by_day.values() if scope_ids and s >= scope_ids)
        user = con.execute("SELECT current_streak, longest_streak FROM users WHERE id = ?", (user_id,)).fetchone()
        return {
            "total": total, "perfect_days": perfect, "per_chore": per_chore,
            "days_active": len(by_day),
            "current_streak": user["current_streak"] if user else 0,
            "longest_streak": user["longest_streak"] if user else 0,
        }

    def _check_achievements(self, con: sqlite3.Connection, user_id: int) -> list[dict[str, Any]]:
        totals = self._totals(con, user_id)
        owned = {r["achievement_id"] for r in con.execute(
            "SELECT achievement_id FROM user_achievements WHERE user_id = ?", (user_id,))}
        new: list[dict[str, Any]] = []
        for a in con.execute("SELECT * FROM achievements").fetchall():
            if a["id"] in owned:
                continue
            met = False
            if a["category"] in ("general", "chore"):
                met = totals["total"] >= a["threshold"]
            elif a["category"] == "streak":
                met = totals["longest_streak"] >= a["threshold"]
            elif a["category"] == "perfect":
                met = totals["perfect_days"] >= a["threshold"]
            if met:
                con.execute("INSERT OR IGNORE INTO user_achievements (user_id, achievement_id) VALUES (?, ?)",
                            (user_id, a["id"]))
                new.append(dict(a))
        if new:
            con.commit()
        return new

    # --- State ---

    def _heatmap(self, con: sqlite3.Connection, user_id: int, scope: list[sqlite3.Row], year: int) -> dict[str, Any]:
        scope_ids = {c["id"] for c in scope}
        weights = {c["id"]: c["weight"] for c in scope}
        total_w = sum(weights.values()) or 1
        start = date(year, 1, 1)
        end = date(year, 12, 31)
        rows = con.execute(
            "SELECT chore_id, completed_on FROM completions WHERE user_id = ? AND completed_on >= ? AND completed_on <= ?",
            (user_id, start.isoformat(), end.isoformat()),
        ).fetchall()
        by_day: dict[str, set[int]] = {}
        for r in rows:
            if r["chore_id"] in scope_ids:
                by_day.setdefault(r["completed_on"], set()).add(r["chore_id"])
        cells = []
        d = start
        while d <= end:
            done = by_day.get(d.isoformat(), set())
            weighted = sum(weights.get(cid, 0) for cid in done)
            level = 0 if weighted <= 0 else max(1, min(4, math.ceil(4 * weighted / total_w)))
            cells.append({"date": d.isoformat(), "count": len(done), "level": level,
                          "is_today": d.isoformat() == _today()})
            d += timedelta(days=1)
        return {"year": year, "cells": cells}

    def _pets(self, con: sqlite3.Connection) -> dict[str, Any]:
        pets = [dict(r) for r in con.execute("SELECT * FROM pets WHERE is_active = 1 ORDER BY name, id")]
        events = [dict(r) for r in con.execute(
            "SELECT e.*, p.name AS pet_name FROM pet_events e JOIN pets p ON p.id = e.pet_id "
            "ORDER BY e.event_on DESC, e.id DESC LIMIT 40")]
        upcoming = [p for p in pets if p.get("next_vet_date") and p["next_vet_date"] <= (date.today() + timedelta(days=30)).isoformat()]
        return {"pets": pets, "events": events, "upcoming_vet": upcoming}

    @staticmethod
    def _service_status(svc: dict[str, Any], odo: int) -> dict[str, Any]:
        miles_left = days_left = None
        if svc.get("interval_miles") and svc.get("last_done_miles") is not None:
            miles_left = svc["last_done_miles"] + svc["interval_miles"] - odo
        if svc.get("interval_days") and svc.get("last_done_on"):
            try:
                nd = date.fromisoformat(svc["last_done_on"]) + timedelta(days=svc["interval_days"])
                days_left = (nd - date.today()).days
            except ValueError:
                days_left = None
        first = not svc.get("last_done_on") and svc.get("last_done_miles") is None
        overdue = (miles_left is not None and miles_left <= 0) or (days_left is not None and days_left <= 0)
        if first:
            label = "Needs first service"
        elif overdue:
            label = "Overdue"
        else:
            parts = []
            if miles_left is not None:
                parts.append(f"{miles_left} mi")
            if days_left is not None:
                parts.append(f"{days_left} days")
            label = "Due in " + " · ".join(parts) if parts else "Due"
        return {"miles_left": miles_left, "days_left": days_left, "overdue": overdue,
                "first_time": first, "label": label}

    def _vehicles(self, con: sqlite3.Connection) -> dict[str, Any]:
        out = []
        upcoming = []
        for v in con.execute("SELECT * FROM vehicles WHERE is_active = 1 ORDER BY name, id").fetchall():
            item = dict(v)
            services = []
            for s in con.execute(
                "SELECT * FROM vehicle_services WHERE vehicle_id = ? AND is_active = 1 ORDER BY id", (v["id"],)
            ).fetchall():
                sd = dict(s)
                sd.update(self._service_status(sd, int(v["odometer"] or 0)))
                services.append(sd)
                if (not sd["first_time"]) and (sd["overdue"] or
                        (sd["days_left"] is not None and sd["days_left"] <= 30) or
                        (sd["miles_left"] is not None and sd["miles_left"] <= 500)):
                    upcoming.append({"vehicle_name": v["name"], "vehicle_emoji": v["emoji"], **sd})
            item["services"] = services
            item["events"] = [dict(r) for r in con.execute(
                "SELECT * FROM vehicle_events WHERE vehicle_id = ? ORDER BY event_on DESC, id DESC LIMIT 15", (v["id"],))]
            item["total_cost"] = round(float(con.execute(
                "SELECT COALESCE(SUM(cost), 0) AS c FROM vehicle_events WHERE vehicle_id = ?", (v["id"],)
            ).fetchone()["c"]), 2)
            out.append(item)
        return {"vehicles": out, "upcoming_services": upcoming}

    def _digest_data(self, con: sqlite3.Connection) -> dict[str, Any]:
        start = (date.today() - timedelta(days=6)).isoformat()
        members = []
        for u in con.execute("SELECT * FROM users ORDER BY id").fetchall():
            done = con.execute(
                "SELECT COUNT(*) AS c FROM completions WHERE user_id = ? AND completed_on >= ?",
                (u["id"], start),
            ).fetchone()["c"]
            members.append({"id": u["id"], "name": u["name"], "level": u["level"],
                            "xp": u["xp_total"], "streak": u["current_streak"], "week_chores": done,
                            "coins": self._coins(con, u["id"])})
        top = con.execute(
            "SELECT ch.emoji, ch.name, COUNT(*) AS count FROM completions co JOIN chores ch ON ch.id = co.chore_id "
            "WHERE co.completed_on >= ? GROUP BY ch.id ORDER BY count DESC, ch.id LIMIT 5", (start,)
        ).fetchall()
        return {
            "week_start": start, "week_end": _today(),
            "members": members,
            "top_chores": [dict(r) for r in top],
            "total_week": sum(m["week_chores"] for m in members),
        }

    def get_state(self, user_id: int | None = None) -> dict[str, Any]:
        with self._lock:
            con = self.db()
            try:
                members = [dict(r) for r in con.execute("SELECT * FROM users ORDER BY id").fetchall()]
                current = next((m for m in members if m["id"] == user_id), None) or (members[0] if members else None)
                uid = current["id"] if current else None
                if uid is not None:
                    self.recompute_user(con, uid)
                    self._check_achievements(con, uid)
                    current = dict(con.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone())

                rooms = [dict(r) for r in con.execute("SELECT * FROM rooms ORDER BY sort_order, id").fetchall()]
                chores_all = [dict(r) for r in con.execute("SELECT * FROM chores WHERE is_active = 1 ORDER BY sort_order, id").fetchall()]
                today = _today()
                done_today: set[int] = set()
                scope: list[sqlite3.Row] = []
                assigned_ids: list[int] = []
                if uid is not None:
                    scope = self._scope_chores(con, uid)
                    done_today = {r["chore_id"] for r in con.execute(
                        "SELECT chore_id FROM completions WHERE user_id = ? AND completed_on = ?", (uid, today))}
                    assigned_ids = [r["chore_id"] for r in con.execute(
                        "SELECT chore_id FROM assignments WHERE user_id = ?", (uid,))]
                    self._totals_cache = self._totals(con, uid)
                    totals = self._totals_cache
                    coins = self._coins(con, uid)
                    effects = self._effects(con, uid)
                    level = int(current["level"]) if current else 1
                    xp = int(current["xp_total"]) if current else 0
                    level_pct = 0.0
                    base = xp_for_level(level)
                    need = 100 * level
                    if need:
                        level_pct = min(100.0, round(((xp - base) / need) * 100, 1))
                else:
                    totals = {"total": 0, "perfect_days": 0, "per_chore": {}, "days_active": 0,
                              "current_streak": 0, "longest_streak": 0}
                    coins = 0
                    effects = {}
                    level_pct = 0.0
                    scope = []

                scope_ids = {c["id"] for c in scope}
                today_chores = []
                for c in chores_all:
                    if scope_ids and c["id"] not in scope_ids:
                        continue
                    d = date.today()
                    eff = effects
                    xp_preview = self._day_xp({c["id"]}, {c["id"]: c["weight"]}, {c["id"]: c["category"]}, eff, d)
                    today_chores.append({**c, "done": c["id"] in done_today, "xp_preview": xp_preview})

                rewards = [dict(r) for r in con.execute("SELECT * FROM rewards WHERE is_active = 1 ORDER BY sort_order, id")]
                redemptions = [dict(r) for r in con.execute(
                    "SELECT r.*, u.name AS user_name, rw.name AS reward_name, rw.emoji AS reward_emoji "
                    "FROM redemptions r JOIN users u ON u.id = r.user_id JOIN rewards rw ON rw.id = r.reward_id "
                    "ORDER BY r.id DESC LIMIT 50")]
                ach_all = [dict(r) for r in con.execute("SELECT * FROM achievements ORDER BY id")]
                unlocked = set()
                if uid is not None:
                    unlocked = {r["achievement_id"] for r in con.execute(
                        "SELECT achievement_id FROM user_achievements WHERE user_id = ?", (uid,))}
                for a in ach_all:
                    a["unlocked"] = a["id"] in unlocked

                user_skills = set()
                if uid is not None:
                    user_skills = {r["skill_id"] for r in con.execute(
                        "SELECT skill_id FROM user_skills WHERE user_id = ?", (uid,))}
                skills = [dict(r) for r in con.execute("SELECT * FROM skills ORDER BY tier, id")]
                for s in skills:
                    s["unlocked"] = s["id"] in user_skills
                    s["can_unlock"] = (
                        uid is not None and s["id"] not in user_skills
                        and (not s["parent_id"] or s["parent_id"] in user_skills)
                        and int(current["skill_points"] if current else 0) >= s["cost"]
                    )

                pets = self._pets(con)
                vehicles = self._vehicles(con)
                errands = [dict(r) for r in con.execute("SELECT * FROM errands ORDER BY status, due_on, id")]
                events = [dict(r) for r in con.execute("SELECT * FROM household_events ORDER BY event_on, id LIMIT 60")]
                heatmap = self._heatmap(con, uid, scope, date.today().year) if uid is not None else {"year": date.today().year, "cells": []}
                digest = self._digest_data(con)
                mode = con.execute("SELECT value FROM settings WHERE key = 'redemptions_mode'").fetchone()["value"]

                return {
                    "ok": True,
                    "today": today,
                    "members": members,
                    "current_user": current,
                    "coins": coins,
                    "level_pct": level_pct,
                    "totals": totals,
                    "rooms": rooms,
                    "chores": chores_all,
                    "today_chores": today_chores,
                    "assigned_ids": assigned_ids,
                    "rewards": rewards,
                    "redemptions": redemptions,
                    "redemptions_mode": mode,
                    "achievements": ach_all,
                    "skills": skills,
                    "heatmap": heatmap,
                    "pets": pets,
                    "vehicles": vehicles,
                    "errands": errands,
                    "events": events,
                    "digest": digest,
                }
            finally:
                con.close()

    # --- Members ---

    def add_member(self, name: str, role: str = "member") -> dict[str, Any]:
        name = name.strip()[:64]
        if not name:
            raise ValueError("Name is required")
        with self._lock:
            con = self.db()
            try:
                role = role if role in ("owner", "admin", "member") else "member"
                cur = con.execute("INSERT INTO users (name, role) VALUES (?, ?)", (name, role))
                con.commit()
                return {"ok": True, "id": int(cur.lastrowid or 0)}
            finally:
                con.close()

    def delete_member(self, user_id: int) -> dict[str, Any]:
        with self._lock:
            con = self.db()
            try:
                con.execute("DELETE FROM users WHERE id = ?", (user_id,))
                con.commit()
                return {"ok": True}
            finally:
                con.close()

    # --- Chores / rooms ---

    def save_chore(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            con = self.db()
            try:
                name = str(payload.get("name") or "").strip() or "Untitled chore"
                emoji = str(payload.get("emoji") or "🧹")
                category = str(payload.get("category") or "household")
                room = str(payload.get("room") or "")
                weight = max(1, int(payload.get("weight") or 1))
                cid = payload.get("id")
                if cid:
                    con.execute(
                        "UPDATE chores SET name=?, emoji=?, category=?, room=?, weight=? WHERE id=?",
                        (name, emoji, category, room, weight, int(cid)),
                    )
                else:
                    cur = con.execute(
                        "INSERT INTO chores (name, emoji, category, room, weight, sort_order) "
                        "VALUES (?, ?, ?, ?, ?, (SELECT COALESCE(MAX(sort_order), 0) + 1 FROM chores))",
                        (name, emoji, category, room, weight),
                    )
                    cid = cur.lastrowid
                con.commit()
                return {"ok": True, "id": int(cid or 0)}
            finally:
                con.close()

    def delete_chore(self, chore_id: int) -> dict[str, Any]:
        with self._lock:
            con = self.db()
            try:
                con.execute("DELETE FROM chores WHERE id = ?", (chore_id,))
                con.commit()
                return {"ok": True}
            finally:
                con.close()

    def save_room(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            con = self.db()
            try:
                label = str(payload.get("label") or "").strip()
                if not label:
                    raise ValueError("Room name is required")
                key = str(payload.get("key") or label).strip().lower().replace(" ", "_")[:40]
                con.execute(
                    "INSERT INTO rooms (key, label, sort_order) VALUES (?, ?, (SELECT COALESCE(MAX(sort_order), 0) + 1 FROM rooms)) "
                    "ON CONFLICT(key) DO UPDATE SET label = excluded.label",
                    (key, label),
                )
                con.commit()
                return {"ok": True, "key": key}
            finally:
                con.close()

    def delete_room(self, key: str) -> dict[str, Any]:
        with self._lock:
            con = self.db()
            try:
                con.execute("UPDATE chores SET room = '' WHERE room = ?", (key,))
                con.execute("DELETE FROM rooms WHERE key = ?", (key,))
                con.commit()
                return {"ok": True}
            finally:
                con.close()

    # --- Completions ---

    def toggle_chore(self, user_id: int, chore_id: int, day: str | None = None) -> dict[str, Any]:
        day = day or _today()
        with self._lock:
            con = self.db()
            try:
                existing = con.execute(
                    "SELECT id FROM completions WHERE user_id = ? AND chore_id = ? AND completed_on = ?",
                    (user_id, chore_id, day),
                ).fetchone()
                if existing:
                    con.execute("DELETE FROM completions WHERE id = ?", (existing["id"],))
                    done = False
                else:
                    con.execute(
                        "INSERT INTO completions (user_id, chore_id, completed_on) VALUES (?, ?, ?)",
                        (user_id, chore_id, day),
                    )
                    done = True
                con.commit()
                stats = self.recompute_user(con, user_id)
                new_ach = self._check_achievements(con, user_id) if done else []
                return {"ok": True, "done": done, "stats": stats, "new_achievements": new_ach,
                        "coins": self._coins(con, user_id)}
            finally:
                con.close()

    def complete_room(self, user_id: int, room_key: str, day: str | None = None) -> dict[str, Any]:
        day = day or _today()
        with self._lock:
            con = self.db()
            try:
                scope = self._scope_chores(con, user_id)
                room_ids = [c["id"] for c in scope if c["room"] == room_key]
                if not room_ids:
                    return {"ok": True, "done": False, "changed": 0}
                ph = ",".join("?" for _ in room_ids)
                done_ids = {r["chore_id"] for r in con.execute(
                    f"SELECT chore_id FROM completions WHERE user_id = ? AND completed_on = ? AND chore_id IN ({ph})",
                    [user_id, day] + room_ids,
                )}
                if len(done_ids) == len(room_ids):
                    con.execute(
                        f"DELETE FROM completions WHERE user_id = ? AND completed_on = ? AND chore_id IN ({ph})",
                        [user_id, day] + room_ids,
                    )
                    changed, done = len(room_ids), False
                else:
                    todo = [cid for cid in room_ids if cid not in done_ids]
                    con.executemany(
                        "INSERT OR IGNORE INTO completions (user_id, chore_id, completed_on) VALUES (?, ?, ?)",
                        [(user_id, cid, day) for cid in todo],
                    )
                    changed, done = len(todo), True
                con.commit()
                self.recompute_user(con, user_id)
                return {"ok": True, "done": done, "changed": changed}
            finally:
                con.close()

    def save_assignments(self, user_id: int, chore_ids: list[int]) -> dict[str, Any]:
        with self._lock:
            con = self.db()
            try:
                con.execute("DELETE FROM assignments WHERE user_id = ?", (user_id,))
                con.executemany(
                    "INSERT OR IGNORE INTO assignments (user_id, chore_id) VALUES (?, ?)",
                    [(user_id, int(cid)) for cid in chore_ids],
                )
                con.commit()
                self.recompute_user(con, user_id)
                return {"ok": True}
            finally:
                con.close()

    # --- Rewards / skills ---

    def save_reward(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            con = self.db()
            try:
                name = str(payload.get("name") or "").strip() or "Reward"
                emoji = str(payload.get("emoji") or "🎁")
                cost = max(1, int(payload.get("cost") or 10))
                rid = payload.get("id")
                if rid:
                    con.execute("UPDATE rewards SET name=?, emoji=?, cost=? WHERE id=?",
                                (name, emoji, cost, int(rid)))
                else:
                    cur = con.execute(
                        "INSERT INTO rewards (name, emoji, cost, sort_order) "
                        "VALUES (?, ?, ?, (SELECT COALESCE(MAX(sort_order), 0) + 1 FROM rewards))",
                        (name, emoji, cost),
                    )
                    rid = cur.lastrowid
                con.commit()
                return {"ok": True, "id": int(rid or 0)}
            finally:
                con.close()

    def delete_reward(self, reward_id: int) -> dict[str, Any]:
        with self._lock:
            con = self.db()
            try:
                con.execute("DELETE FROM rewards WHERE id = ?", (reward_id,))
                con.commit()
                return {"ok": True}
            finally:
                con.close()

    def redeem_reward(self, user_id: int, reward_id: int) -> dict[str, Any]:
        with self._lock:
            con = self.db()
            try:
                reward = con.execute("SELECT * FROM rewards WHERE id = ? AND is_active = 1", (reward_id,)).fetchone()
                if not reward:
                    raise ValueError("Unknown reward")
                mode = con.execute("SELECT value FROM settings WHERE key = 'redemptions_mode'").fetchone()["value"]
                if mode == "approval":
                    con.execute(
                        "INSERT INTO redemptions (user_id, reward_id, cost, redeemed_on, status) VALUES (?, ?, ?, ?, 'pending')",
                        (user_id, reward_id, reward["cost"], _today()),
                    )
                    status = "pending"
                else:
                    if self._coins(con, user_id) < reward["cost"]:
                        raise ValueError("Not enough coins")
                    con.execute(
                        "INSERT INTO redemptions (user_id, reward_id, cost, redeemed_on) VALUES (?, ?, ?, ?)",
                        (user_id, reward_id, reward["cost"], _today()),
                    )
                    status = "approved"
                con.commit()
                return {"ok": True, "status": status, "coins": self._coins(con, user_id)}
            finally:
                con.close()

    def resolve_redemption(self, redemption_id: int, action: str) -> dict[str, Any]:
        with self._lock:
            con = self.db()
            try:
                row = con.execute("SELECT * FROM redemptions WHERE id = ? AND status = 'pending'", (redemption_id,)).fetchone()
                if not row:
                    raise ValueError("No pending redemption")
                if action == "approve":
                    if self._coins(con, row["user_id"]) < row["cost"]:
                        raise ValueError("Member does not have enough coins")
                    con.execute("UPDATE redemptions SET status = 'approved', resolved_at = ? WHERE id = ?",
                                (_today(), redemption_id))
                else:
                    con.execute("UPDATE redemptions SET status = 'declined', resolved_at = ? WHERE id = ?",
                                (_today(), redemption_id))
                con.commit()
                return {"ok": True}
            finally:
                con.close()

    def set_mode(self, mode: str) -> dict[str, Any]:
        if mode not in ("instant", "approval"):
            raise ValueError("Invalid mode")
        with self._lock:
            con = self.db()
            try:
                con.execute("INSERT INTO settings (key, value) VALUES ('redemptions_mode', ?) "
                            "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (mode,))
                con.commit()
                return {"ok": True, "mode": mode}
            finally:
                con.close()

    def unlock_skill(self, user_id: int, skill_id: int) -> dict[str, Any]:
        with self._lock:
            con = self.db()
            try:
                user = con.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
                skill = con.execute("SELECT * FROM skills WHERE id = ?", (skill_id,)).fetchone()
                if not user or not skill:
                    raise ValueError("Unknown user or skill")
                owned = {r["skill_id"] for r in con.execute("SELECT skill_id FROM user_skills WHERE user_id = ?", (user_id,))}
                if skill_id in owned:
                    raise ValueError("Skill already unlocked")
                if skill["parent_id"] and skill["parent_id"] not in owned:
                    raise ValueError("Unlock the previous skill first")
                self.recompute_user(con, user_id)
                pts = con.execute("SELECT skill_points FROM users WHERE id = ?", (user_id,)).fetchone()["skill_points"]
                if pts < skill["cost"]:
                    raise ValueError("Not enough skill points")
                con.execute("INSERT INTO user_skills (user_id, skill_id) VALUES (?, ?)", (user_id, skill_id))
                con.commit()
                self.recompute_user(con, user_id)
                return {"ok": True}
            finally:
                con.close()

    # --- Pets ---

    def save_pet(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            con = self.db()
            try:
                name = str(payload.get("name") or "").strip()
                if not name:
                    raise ValueError("Pet name is required")
                vals = (name, str(payload.get("emoji") or "🐾"), str(payload.get("pet_type") or "pet"),
                        str(payload.get("breed") or ""), str(payload.get("notes") or ""),
                        str(payload.get("vet_name") or ""), payload.get("next_vet_date") or None)
                pid = payload.get("id")
                if pid:
                    con.execute(
                        "UPDATE pets SET name=?, emoji=?, pet_type=?, breed=?, notes=?, vet_name=?, next_vet_date=? WHERE id=?",
                        (*vals, int(pid)),
                    )
                else:
                    cur = con.execute(
                        "INSERT INTO pets (name, emoji, pet_type, breed, notes, vet_name, next_vet_date) VALUES (?,?,?,?,?,?,?)",
                        vals,
                    )
                    pid = cur.lastrowid
                con.commit()
                return {"ok": True, "id": int(pid or 0)}
            finally:
                con.close()

    def delete_pet(self, pet_id: int) -> dict[str, Any]:
        with self._lock:
            con = self.db()
            try:
                con.execute("UPDATE pets SET is_active = 0 WHERE id = ?", (pet_id,))
                con.commit()
                return {"ok": True}
            finally:
                con.close()

    def add_pet_event(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            con = self.db()
            try:
                con.execute(
                    "INSERT INTO pet_events (pet_id, user_id, event_type, note, event_on) VALUES (?, ?, ?, ?, ?)",
                    (int(payload.get("pet_id") or 0), payload.get("user_id") or None,
                     str(payload.get("event_type") or "note"), str(payload.get("note") or ""),
                     payload.get("event_on") or _today()),
                )
                con.commit()
                return {"ok": True}
            finally:
                con.close()

    # --- Vehicles ---

    def save_vehicle(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            con = self.db()
            try:
                name = str(payload.get("name") or "").strip() or "Vehicle"
                vtype = str(payload.get("vehicle_type") or "car")
                emoji = VEHICLE_TYPES.get(vtype, ("🚗", "Car"))[0]
                is_ev = 1 if vtype == "electric" else 0
                vals = (name, vtype, emoji, str(payload.get("make") or ""), str(payload.get("model") or ""),
                        payload.get("year") or None, str(payload.get("plate") or ""),
                        int(payload.get("odometer") or 0), str(payload.get("notes") or ""), is_ev)
                vid = payload.get("id")
                if vid:
                    con.execute(
                        "UPDATE vehicles SET name=?, vehicle_type=?, emoji=?, make=?, model=?, year=?, plate=?, odometer=?, notes=?, is_electric=? WHERE id=?",
                        (*vals, int(vid)),
                    )
                else:
                    cur = con.execute(
                        "INSERT INTO vehicles (name, vehicle_type, emoji, make, model, year, plate, odometer, notes, is_electric) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?)", vals,
                    )
                    vid = cur.lastrowid
                    for sname, semoji, miles, days in (EV_SERVICES if is_ev else DEFAULT_SERVICES):
                        con.execute(
                            "INSERT INTO vehicle_services (vehicle_id, name, emoji, interval_miles, interval_days) VALUES (?,?,?,?,?)",
                            (vid, sname, semoji, miles, days),
                        )
                con.commit()
                return {"ok": True, "id": int(vid or 0)}
            finally:
                con.close()

    def add_vehicle_event(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            con = self.db()
            try:
                vid = int(payload.get("vehicle_id") or 0)
                if not con.execute("SELECT 1 FROM vehicles WHERE id = ?", (vid,)).fetchone():
                    raise ValueError("Unknown vehicle")
                event_on = payload.get("event_on") or _today()
                odo = payload.get("odometer")
                sid = payload.get("service_id") or None
                etype = str(payload.get("event_type") or ("service" if sid else "note"))
                con.execute(
                    "INSERT INTO vehicle_events (vehicle_id, service_id, event_type, event_on, odometer, cost, note) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (vid, sid, etype, event_on, odo, float(payload.get("cost") or 0), str(payload.get("note") or "")),
                )
                if odo:
                    con.execute("UPDATE vehicles SET odometer = MAX(odometer, ?) WHERE id = ?", (int(odo), vid))
                if sid:
                    con.execute(
                        "UPDATE vehicle_services SET last_done_on = ?, last_done_miles = COALESCE(?, last_done_miles) WHERE id = ?",
                        (event_on, odo, sid),
                    )
                con.commit()
                return {"ok": True}
            finally:
                con.close()

    def delete_vehicle(self, vehicle_id: int) -> dict[str, Any]:
        with self._lock:
            con = self.db()
            try:
                con.execute("UPDATE vehicles SET is_active = 0 WHERE id = ?", (vehicle_id,))
                con.commit()
                return {"ok": True}
            finally:
                con.close()

    # --- Errands / calendar ---

    def save_errand(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            con = self.db()
            try:
                name = str(payload.get("name") or "").strip()
                if not name:
                    raise ValueError("Errand name is required")
                cur = con.execute(
                    "INSERT INTO errands (name, emoji, quantity, assignee, due_on) VALUES (?, ?, ?, ?, ?)",
                    (name, str(payload.get("emoji") or "🛒"), int(payload.get("quantity") or 1),
                     str(payload.get("assignee") or ""), payload.get("due_on") or None),
                )
                con.commit()
                return {"ok": True, "id": int(cur.lastrowid or 0)}
            finally:
                con.close()

    def update_errand(self, errand_id: int, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            con = self.db()
            try:
                if "status" in patch:
                    status = "done" if patch["status"] == "done" else "open"
                    con.execute("UPDATE errands SET status = ? WHERE id = ?", (status, errand_id))
                con.commit()
                return {"ok": True}
            finally:
                con.close()

    def delete_errand(self, errand_id: int) -> dict[str, Any]:
        with self._lock:
            con = self.db()
            try:
                con.execute("DELETE FROM errands WHERE id = ?", (errand_id,))
                con.commit()
                return {"ok": True}
            finally:
                con.close()

    def save_event(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            con = self.db()
            try:
                title = str(payload.get("title") or "").strip()
                if not title:
                    raise ValueError("Event title is required")
                con.execute(
                    "INSERT INTO household_events (title, event_on, event_type, note) VALUES (?, ?, ?, ?)",
                    (title, payload.get("event_on") or _today(),
                     str(payload.get("event_type") or "event"), str(payload.get("note") or "")),
                )
                con.commit()
                return {"ok": True}
            finally:
                con.close()

    def delete_event(self, event_id: int) -> dict[str, Any]:
        with self._lock:
            con = self.db()
            try:
                con.execute("DELETE FROM household_events WHERE id = ?", (event_id,))
                con.commit()
                return {"ok": True}
            finally:
                con.close()
