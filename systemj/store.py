"""Dual-backend atomic persistence store for SystemJ.

- Local development & tests: SQLite (WAL + BEGIN IMMEDIATE transactions)
- Production (Vercel): Upstash Redis REST API (atomic Lua EVAL with hash-tagged keys)

Supports both single-text {id, text} and bilingual paired {id, en, bn} entries cleanly:
- Prefers unused entries matching the customer's detected/selected language ('en' or 'bn'),
  falling back to any remaining unused entry when that language bucket is exhausted.
- Never checks or stores empty string hashes (so single-language entries never collide).
- Zero duplicate draft allocation even under 50+ simultaneous requests.
- Preserves existing ON/OFF toggle and usage history across deployments.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .config import Settings
from .inventory import detect_language, hash_text, normalize_text, validate_starter_entry


class StoreError(Exception):
    """Base store error."""


class StoreUnavailableError(StoreError):
    """Raised when persistent storage is unreachable, misconfigured, or corrupt."""


class DuplicateStarterError(StoreError):
    """Raised when adding a starter with duplicate ID or normalized text."""


class StarterInUseError(StoreError):
    """Raised when trying to delete a starter that has already been issued."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _format_entry_response(status: str, item: dict[str, Any]) -> dict[str, Any]:
    """Build consistent API response supporting both single-text and paired entries."""
    out: dict[str, Any] = {
        "status": status,
        "id": item["id"],
        "lang": item.get("lang") or ("both" if (item.get("en") and item.get("bn")) else detect_language(item.get("text") or item.get("bn") or item.get("en") or "")),
    }
    if item.get("text"):
        out["text"] = item["text"]
    if item.get("en"):
        out["en"] = item["en"]
    if item.get("bn"):
        out["bn"] = item["bn"]
    return out


def _order_candidates(pool: list[dict[str, Any]], norm_lang: str) -> list[dict[str, Any]]:
    """Shuffle preferred-language entries first, then remaining entries as fallback."""
    rng = secrets.SystemRandom()
    preferred: list[dict[str, Any]] = []
    other: list[dict[str, Any]] = []
    for item in pool:
        item_lang = item.get("lang") or ("both" if (item.get("en") and item.get("bn")) else "en")
        if item_lang == "both" or item_lang == norm_lang:
            preferred.append(item)
        else:
            other.append(item)
    rng.shuffle(preferred)
    rng.shuffle(other)
    return preferred + other


# ---------------------------------------------------------------------------
# Upstash Redis Lua Scripts (atomic single-threaded execution on Redis)
# ---------------------------------------------------------------------------

_LUA_SET_POWER = """
local s = KEYS[1]
local act = KEYS[2]
local power = ARGV[1]
local ts = ARGV[2]
redis.call('HSET', s, 'active', power, 'updated_at', ts)
local ev = cjson.encode({ts=ts, event='system_'..power, detail='System turned '..string.upper(power), lang=''})
redis.call('LPUSH', act, ev)
redis.call('LTRIM', act, 0, 99)
return power
"""

_LUA_PICK = """
local s = KEYS[1]
local act = KEYS[2]
local rid = ARGV[1]
local lang = ARGV[2]
local ts = ARGV[3]
local count = tonumber(ARGV[4])

local active = redis.call('HGET', s, 'active') or 'off'
if active ~= 'on' then
  return {'off', ''}
end

redis.call('HINCRBY', s, 'stat:preview_requests', 1)

local existing = redis.call('HGET', s, 'req:'..rid)
if existing then
  return {'replay', existing}
end

if count == 0 then
  return {'empty', ''}
end

for i = 0, count - 1 do
  local base = 5 + (i * 3)
  local eid = ARGV[base]
  local eh = ARGV[base + 1]
  local bh = ARGV[base + 2]
  local used_id = redis.call('HEXISTS', s, 'used:'..eid)
  local used_eh = (eh ~= '') and redis.call('HEXISTS', s, 'used_en:'..eh) or 0
  local used_bh = (bh ~= '') and redis.call('HEXISTS', s, 'used_bn:'..bh) or 0
  if used_id == 0 and used_eh == 0 and used_bh == 0 then
    redis.call('HSET', s, 'used:'..eid, ts)
    if eh ~= '' then redis.call('HSET', s, 'used_en:'..eh, eid) end
    if bh ~= '' then redis.call('HSET', s, 'used_bn:'..bh, eid) end
    redis.call('HSET', s, 'req:'..rid, eid)
    redis.call('HINCRBY', s, 'stat:drafts_issued', 1)
    if lang == 'bn' then
      redis.call('HINCRBY', s, 'stat:lang_bn', 1)
    else
      redis.call('HINCRBY', s, 'stat:lang_en', 1)
    end
    local ev = cjson.encode({ts=ts, event='draft_issued', detail=eid, lang=lang})
    redis.call('LPUSH', act, ev)
    redis.call('LTRIM', act, 0, 99)
    return {'new', eid}
  end
end

redis.call('HINCRBY', s, 'stat:exhausted_hits', 1)
local ev = cjson.encode({ts=ts, event='inventory_exhausted', detail='No unused starter remaining', lang=lang})
redis.call('LPUSH', act, ev)
redis.call('LTRIM', act, 0, 99)
return {'empty', ''}
"""

_LUA_RECORD_EVENT = """
local s = KEYS[1]
local act = KEYS[2]
local ev_type = ARGV[1]
local dedup_key = ARGV[2]
local lang = ARGV[3]
local detail = ARGV[4]
local ts = ARGV[5]

if dedup_key ~= '' then
  local inserted = redis.call('HSETNX', s, 'ev:'..dedup_key, ts)
  if inserted == 0 then
    return 0
  end
end

if ev_type == 'copy_success' then
  redis.call('HINCRBY', s, 'stat:clipboard_success', 1)
elseif ev_type == 'redirect' then
  redis.call('HINCRBY', s, 'stat:redirects', 1)
elseif ev_type == 'lang_switch' then
  if lang == 'bn' then
    redis.call('HINCRBY', s, 'stat:lang_switch_bn', 1)
  else
    redis.call('HINCRBY', s, 'stat:lang_switch_en', 1)
  end
end

local ev = cjson.encode({ts=ts, event=ev_type, detail=detail, lang=lang})
redis.call('LPUSH', act, ev)
redis.call('LTRIM', act, 0, 99)
return 1
"""

_LUA_RATE_LIMIT = """
local k = KEYS[1]
local max_req = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local cur = redis.call('INCR', k)
if cur == 1 then
  redis.call('EXPIRE', k, window)
end
local ttl = redis.call('TTL', k)
if ttl < 0 then
  ttl = window
end
if cur > max_req then
  return {0, ttl}
end
return {1, 0}
"""


# ---------------------------------------------------------------------------
# SQLite Store (local development & automated tests)
# ---------------------------------------------------------------------------


class SQLiteStore:
    """Thread-safe & process-safe SQLite store mirroring the Upstash Redis Lua contract."""

    backend_name = "sqlite"

    def __init__(self, db_path: Path, campaign_id: str, base_pool: list[dict[str, str]]) -> None:
        self.db_path = Path(db_path)
        self.campaign_id = campaign_id
        self.base_pool = base_pool
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=20.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=20000;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _ensure_schema(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    campaign TEXT NOT NULL,
                    k TEXT NOT NULL,
                    v TEXT NOT NULL,
                    PRIMARY KEY (campaign, k)
                );
                CREATE TABLE IF NOT EXISTS used_ids (
                    campaign TEXT NOT NULL,
                    entry_id TEXT NOT NULL,
                    issued_at TEXT NOT NULL,
                    lang TEXT NOT NULL,
                    PRIMARY KEY (campaign, entry_id)
                );
                CREATE TABLE IF NOT EXISTS used_hashes (
                    campaign TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    text_hash TEXT NOT NULL,
                    entry_id TEXT NOT NULL,
                    PRIMARY KEY (campaign, kind, text_hash)
                );
                CREATE TABLE IF NOT EXISTS requests (
                    campaign TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    entry_id TEXT NOT NULL,
                    issued_at TEXT NOT NULL,
                    PRIMARY KEY (campaign, request_id)
                );
                CREATE TABLE IF NOT EXISTS dedup_events (
                    campaign TEXT NOT NULL,
                    event_key TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (campaign, event_key)
                );
                CREATE TABLE IF NOT EXISTS custom_starters (
                    campaign TEXT NOT NULL,
                    id TEXT NOT NULL,
                    en TEXT NOT NULL,
                    bn TEXT NOT NULL,
                    en_hash TEXT NOT NULL,
                    bn_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (campaign, id)
                );
                CREATE TABLE IF NOT EXISTS activity (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    campaign TEXT NOT NULL,
                    ts TEXT NOT NULL,
                    event TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    lang TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS rate_limits (
                    campaign TEXT NOT NULL,
                    bucket TEXT NOT NULL,
                    count INTEGER NOT NULL,
                    reset_at INTEGER NOT NULL,
                    PRIMARY KEY (campaign, bucket)
                );
                """
            )
        except sqlite3.Error as exc:
            raise StoreUnavailableError("Unable to initialize SQLite storage.") from exc
        finally:
            conn.close()

    def _meta_get(self, conn: sqlite3.Connection, key: str, default: str = "") -> str:
        row = conn.execute(
            "SELECT v FROM meta WHERE campaign=? AND k=?", (self.campaign_id, key)
        ).fetchone()
        return row[0] if row else default

    def _meta_set(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute(
            "INSERT INTO meta (campaign, k, v) VALUES (?, ?, ?) "
            "ON CONFLICT(campaign, k) DO UPDATE SET v=excluded.v",
            (self.campaign_id, key, value),
        )

    def _meta_incr(self, conn: sqlite3.Connection, key: str, delta: int = 1) -> int:
        cur = int(self._meta_get(conn, key, "0"))
        nxt = cur + delta
        self._meta_set(conn, key, str(nxt))
        return nxt

    def _log_activity(self, conn: sqlite3.Connection, event: str, detail: str, lang: str = "") -> None:
        conn.execute(
            "INSERT INTO activity (campaign, ts, event, detail, lang) VALUES (?, ?, ?, ?, ?)",
            (self.campaign_id, _utc_now(), event, detail, lang),
        )
        conn.execute(
            "DELETE FROM activity WHERE campaign=? AND id NOT IN "
            "(SELECT id FROM activity WHERE campaign=? ORDER BY id DESC LIMIT 100)",
            (self.campaign_id, self.campaign_id),
        )

    def _full_pool_locked(self, conn: sqlite3.Connection) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
        rows = conn.execute(
            "SELECT id, en, bn, created_at FROM custom_starters WHERE campaign=? ORDER BY created_at ASC, id ASC",
            (self.campaign_id,),
        ).fetchall()
        combined: list[dict[str, Any]] = [
            {**e, "source": "built-in", "created_at": ""} for e in self.base_pool
        ]
        by_id: dict[str, dict[str, Any]] = {e["id"]: e for e in combined}
        for eid, en, bn, created_at in rows:
            en_s = en or ""
            bn_s = bn or ""
            if en_s and bn_s:
                item = {"id": eid, "en": en_s, "bn": bn_s, "text": "", "lang": "both", "source": "custom", "created_at": created_at}
            else:
                single = bn_s or en_s
                lang = "bn" if bn_s else "en"
                item = {"id": eid, "en": en_s, "bn": bn_s, "text": single, "lang": lang, "source": "custom", "created_at": created_at}
            combined.append(item)
            by_id[eid] = item
        return combined, by_id

    def ping(self) -> bool:
        try:
            conn = self._connect()
            try:
                conn.execute("SELECT 1").fetchone()
                return True
            finally:
                conn.close()
        except (sqlite3.Error, StoreError):
            return False

    def get_status(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            active = self._meta_get(conn, "active", "off") == "on"
            updated_at = self._meta_get(conn, "updated_at", "")
            return {"active": active, "updated_at": updated_at}
        except sqlite3.Error as exc:
            raise StoreUnavailableError("SQLite status check failed.") from exc
        finally:
            conn.close()

    def set_power(self, power: str) -> dict[str, Any]:
        if power not in {"on", "off"}:
            raise ValueError("power must be 'on' or 'off'.")
        conn = self._connect()
        try:
            ts = _utc_now()
            conn.execute("BEGIN IMMEDIATE")
            self._meta_set(conn, "active", power)
            self._meta_set(conn, "updated_at", ts)
            self._log_activity(conn, f"system_{power}", f"System turned {power.upper()}")
            conn.execute("COMMIT")
            return {"active": power == "on", "updated_at": ts}
        except sqlite3.Error as exc:
            conn.execute("ROLLBACK")
            raise StoreUnavailableError("Failed to update system status.") from exc
        finally:
            conn.close()

    def get_session_revoked_before(self) -> int:
        conn = self._connect()
        try:
            return int(self._meta_get(conn, "session_revoked_before", "0"))
        except (sqlite3.Error, ValueError):
            return 0
        finally:
            conn.close()

    def revoke_sessions_before(self, epoch_seconds: int) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            self._meta_set(conn, "session_revoked_before", str(int(epoch_seconds)))
            self._log_activity(conn, "admin_logout", "Admin signed out")
            conn.execute("COMMIT")
        except sqlite3.Error as exc:
            conn.execute("ROLLBACK")
            raise StoreUnavailableError("Failed to revoke session.") from exc
        finally:
            conn.close()

    def pick_preview(self, request_id: str, lang: str) -> dict[str, Any]:
        norm_lang = "bn" if lang == "bn" else "en"
        conn = self._connect()
        try:
            ts = _utc_now()
            conn.execute("BEGIN IMMEDIATE")
            if self._meta_get(conn, "active", "off") != "on":
                conn.execute("COMMIT")
                return {"status": "off"}

            self._meta_incr(conn, "stat:preview_requests", 1)

            existing = conn.execute(
                "SELECT entry_id FROM requests WHERE campaign=? AND request_id=?",
                (self.campaign_id, request_id),
            ).fetchone()
            pool, by_id = self._full_pool_locked(conn)
            if not pool:
                conn.execute("COMMIT")
                return {"status": "empty"}
            if existing:
                eid = existing[0]
                item = by_id.get(eid)
                conn.execute("COMMIT")
                if item is None:
                    return {"status": "empty"}
                return _format_entry_response("replay", item)

            used_ids = {
                r[0]
                for r in conn.execute(
                    "SELECT entry_id FROM used_ids WHERE campaign=?", (self.campaign_id,)
                ).fetchall()
            }
            used_en = {
                r[0]
                for r in conn.execute(
                    "SELECT text_hash FROM used_hashes WHERE campaign=? AND kind='en'",
                    (self.campaign_id,),
                ).fetchall()
            }
            used_bn = {
                r[0]
                for r in conn.execute(
                    "SELECT text_hash FROM used_hashes WHERE campaign=? AND kind='bn'",
                    (self.campaign_id,),
                ).fetchall()
            }

            for item in _order_candidates(pool, norm_lang):
                eid = item["id"]
                eh = hash_text(item.get("en", ""))
                bh = hash_text(item.get("bn", ""))
                if eid in used_ids or (eh and eh in used_en) or (bh and bh in used_bn):
                    continue
                conn.execute(
                    "INSERT INTO used_ids (campaign, entry_id, issued_at, lang) VALUES (?, ?, ?, ?)",
                    (self.campaign_id, eid, ts, norm_lang),
                )
                if eh:
                    conn.execute(
                        "INSERT INTO used_hashes (campaign, kind, text_hash, entry_id) VALUES (?, 'en', ?, ?)",
                        (self.campaign_id, eh, eid),
                    )
                if bh:
                    conn.execute(
                        "INSERT INTO used_hashes (campaign, kind, text_hash, entry_id) VALUES (?, 'bn', ?, ?)",
                        (self.campaign_id, bh, eid),
                    )
                conn.execute(
                    "INSERT INTO requests (campaign, request_id, entry_id, issued_at) VALUES (?, ?, ?, ?)",
                    (self.campaign_id, request_id, eid, ts),
                )
                self._meta_incr(conn, "stat:drafts_issued", 1)
                self._meta_incr(conn, f"stat:lang_{norm_lang}", 1)
                self._log_activity(conn, "draft_issued", eid, norm_lang)
                conn.execute("COMMIT")
                return _format_entry_response("new", item)

            self._meta_incr(conn, "stat:exhausted_hits", 1)
            self._log_activity(conn, "inventory_exhausted", "No unused starter remaining", norm_lang)
            conn.execute("COMMIT")
            return {"status": "empty"}
        except sqlite3.Error as exc:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise StoreUnavailableError("Draft allocation failed.") from exc
        finally:
            conn.close()

    def record_event(
        self,
        event_type: str,
        *,
        dedup_key: str = "",
        lang: str = "",
        detail: str = "",
    ) -> bool:
        norm_lang = lang if lang in {"en", "bn"} else ""
        conn = self._connect()
        try:
            ts = _utc_now()
            conn.execute("BEGIN IMMEDIATE")
            if dedup_key:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO dedup_events (campaign, event_key, created_at) VALUES (?, ?, ?)",
                    (self.campaign_id, dedup_key, ts),
                )
                if cur.rowcount == 0:
                    conn.execute("COMMIT")
                    return False

            if event_type == "copy_success":
                self._meta_incr(conn, "stat:clipboard_success", 1)
            elif event_type == "redirect":
                self._meta_incr(conn, "stat:redirects", 1)
            elif event_type == "lang_switch" and norm_lang:
                self._meta_incr(conn, f"stat:lang_switch_{norm_lang}", 1)

            self._log_activity(conn, event_type, detail or event_type, norm_lang)
            conn.execute("COMMIT")
            return True
        except sqlite3.Error as exc:
            conn.execute("ROLLBACK")
            raise StoreUnavailableError("Event logging failed.") from exc
        finally:
            conn.close()

    def check_rate_limit(self, bucket: str, max_requests: int, window_seconds: int) -> tuple[bool, int]:
        now = int(time.time())
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT count, reset_at FROM rate_limits WHERE campaign=? AND bucket=?",
                (self.campaign_id, bucket),
            ).fetchone()
            if not row or row[1] <= now:
                reset_at = now + window_seconds
                conn.execute(
                    "INSERT INTO rate_limits (campaign, bucket, count, reset_at) VALUES (?, ?, 1, ?) "
                    "ON CONFLICT(campaign, bucket) DO UPDATE SET count=1, reset_at=excluded.reset_at",
                    (self.campaign_id, bucket, reset_at),
                )
                conn.execute("COMMIT")
                return True, 0
            count, reset_at = row
            if count >= max_requests:
                conn.execute("COMMIT")
                return False, max(1, reset_at - now)
            conn.execute(
                "UPDATE rate_limits SET count=count+1 WHERE campaign=? AND bucket=?",
                (self.campaign_id, bucket),
            )
            conn.execute("COMMIT")
            return True, 0
        except sqlite3.Error as exc:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise StoreUnavailableError("Rate limiter failed.") from exc
        finally:
            conn.close()

    def get_dashboard(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            active = self._meta_get(conn, "active", "off") == "on"
            updated_at = self._meta_get(conn, "updated_at", "")
            pool, _ = self._full_pool_locked(conn)

            used_rows = conn.execute(
                "SELECT entry_id, issued_at, lang FROM used_ids WHERE campaign=?",
                (self.campaign_id,),
            ).fetchall()
            used_map = {r[0]: {"issued_at": r[1], "lang": r[2]} for r in used_rows}

            used_en_hashes = {
                r[0]
                for r in conn.execute(
                    "SELECT text_hash FROM used_hashes WHERE campaign=? AND kind='en'",
                    (self.campaign_id,),
                ).fetchall()
            }
            used_bn_hashes = {
                r[0]
                for r in conn.execute(
                    "SELECT text_hash FROM used_hashes WHERE campaign=? AND kind='bn'",
                    (self.campaign_id,),
                ).fetchall()
            }

            inventory = []
            remaining = 0
            for item in pool:
                eid = item["id"]
                used_info = used_map.get(eid)
                eh = hash_text(item.get("en", ""))
                bh = hash_text(item.get("bn", ""))
                dup_blocked = (
                    used_info is None
                    and ((eh and eh in used_en_hashes) or (bh and bh in used_bn_hashes))
                )
                status = "issued" if used_info else ("duplicate" if dup_blocked else "available")
                if status == "available":
                    remaining += 1
                inventory.append(
                    {
                        "id": eid,
                        "en": item.get("en", ""),
                        "bn": item.get("bn", ""),
                        "text": item.get("text", ""),
                        "entry_lang": item.get("lang", "both"),
                        "source": item["source"],
                        "status": status,
                        "issued_at": used_info["issued_at"] if used_info else "",
                        "lang": used_info["lang"] if used_info else "",
                    }
                )

            act_rows = conn.execute(
                "SELECT ts, event, detail, lang FROM activity WHERE campaign=? ORDER BY id DESC LIMIT 40",
                (self.campaign_id,),
            ).fetchall()
            activity = [
                {"ts": r[0], "event": r[1], "detail": r[2], "lang": r[3]} for r in act_rows
            ]

            lang_en = int(self._meta_get(conn, "stat:lang_en", "0"))
            lang_bn = int(self._meta_get(conn, "stat:lang_bn", "0"))
            return {
                "active": active,
                "updated_at": updated_at,
                "backend": self.backend_name,
                "campaign_id": self.campaign_id,
                "stats": {
                    "preview_requests": int(self._meta_get(conn, "stat:preview_requests", "0")),
                    "drafts_issued": int(self._meta_get(conn, "stat:drafts_issued", "0")),
                    "remaining_drafts": remaining,
                    "total_inventory": len(pool),
                    "clipboard_success": int(self._meta_get(conn, "stat:clipboard_success", "0")),
                    "redirects": int(self._meta_get(conn, "stat:redirects", "0")),
                    "exhausted_hits": int(self._meta_get(conn, "stat:exhausted_hits", "0")),
                    "lang_en": lang_en,
                    "lang_bn": lang_bn,
                    "lang_switch_en": int(self._meta_get(conn, "stat:lang_switch_en", "0")),
                    "lang_switch_bn": int(self._meta_get(conn, "stat:lang_switch_bn", "0")),
                },
                "exhausted": bool(pool) and remaining == 0,
                "activity": activity,
                "inventory": inventory,
            }
        except sqlite3.Error as exc:
            raise StoreUnavailableError("Dashboard query failed.") from exc
        finally:
            conn.close()

    def add_custom_starter(self, entry: dict[str, Any]) -> dict[str, str]:
        cleaned = validate_starter_entry(entry, enforce_neutral=True)
        en_norm = normalize_text(cleaned["en"]) if cleaned["en"] else ""
        bn_norm = normalize_text(cleaned["bn"]) if cleaned["bn"] else ""
        eh = hash_text(cleaned["en"])
        bh = hash_text(cleaned["bn"])
        ts = _utc_now()

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            pool, _ = self._full_pool_locked(conn)
            for existing in pool:
                if existing["id"] == cleaned["id"]:
                    raise DuplicateStarterError(f"ID '{cleaned['id']}' already exists.")
                if en_norm and existing.get("en") and normalize_text(existing["en"]) == en_norm:
                    raise DuplicateStarterError("An entry with identical English text already exists.")
                if bn_norm and existing.get("bn") and normalize_text(existing["bn"]) == bn_norm:
                    raise DuplicateStarterError("An entry with identical Bengali text already exists.")

            if eh and conn.execute(
                "SELECT 1 FROM used_hashes WHERE campaign=? AND kind='en' AND text_hash=?",
                (self.campaign_id, eh),
            ).fetchone():
                raise DuplicateStarterError("Text matches a previously issued draft and cannot be added.")
            if bh and conn.execute(
                "SELECT 1 FROM used_hashes WHERE campaign=? AND kind='bn' AND text_hash=?",
                (self.campaign_id, bh),
            ).fetchone():
                raise DuplicateStarterError("Text matches a previously issued draft and cannot be added.")

            conn.execute(
                "INSERT INTO custom_starters (campaign, id, en, bn, en_hash, bn_hash, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (self.campaign_id, cleaned["id"], cleaned["en"], cleaned["bn"], eh, bh, ts),
            )
            self._log_activity(conn, "starter_added", cleaned["id"])
            conn.execute("COMMIT")
            return cleaned
        except sqlite3.Error as exc:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise StoreUnavailableError("Failed to add starter entry.") from exc
        finally:
            conn.close()

    def delete_custom_starter(self, entry_id: str) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            exists = conn.execute(
                "SELECT 1 FROM custom_starters WHERE campaign=? AND id=?",
                (self.campaign_id, entry_id),
            ).fetchone()
            if not exists:
                conn.execute("COMMIT")
                raise KeyError("Custom starter not found.")
            used = conn.execute(
                "SELECT 1 FROM used_ids WHERE campaign=? AND entry_id=?",
                (self.campaign_id, entry_id),
            ).fetchone()
            if used:
                conn.execute("COMMIT")
                raise StarterInUseError("Issued starters cannot be deleted so usage history stays intact.")
            conn.execute(
                "DELETE FROM custom_starters WHERE campaign=? AND id=?",
                (self.campaign_id, entry_id),
            )
            self._log_activity(conn, "starter_removed", entry_id)
            conn.execute("COMMIT")
        except sqlite3.Error as exc:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise StoreUnavailableError("Failed to delete starter entry.") from exc
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# Upstash Redis REST Store (production serverless persistence on Vercel)
# ---------------------------------------------------------------------------


class UpstashRedisStore:
    """Atomic Upstash Redis REST API store with single-slot hash tags & Lua EVAL."""

    backend_name = "upstash-redis"

    def __init__(
        self,
        redis_url: str,
        redis_token: str,
        campaign_id: str,
        base_pool: list[dict[str, str]],
        timeout: float = 6.0,
    ) -> None:
        self.redis_url = redis_url.rstrip("/")
        self.redis_token = redis_token
        self.campaign_id = campaign_id
        self.base_pool = base_pool
        self.timeout = timeout
        tag = f"mj:{{{campaign_id}}}"
        self.state_key = f"{tag}:state"
        self.activity_key = f"{tag}:activity"
        self.custom_key = f"{tag}:custom"
        self.rl_prefix = f"{tag}:rl:"

    def _cmd(self, *parts: Any) -> Any:
        if not self.redis_url or not self.redis_token or not self.redis_url.startswith("https://"):
            raise StoreUnavailableError("Upstash Redis credentials are missing or invalid.")
        payload = json.dumps(list(parts)).encode("utf-8")
        req = Request(
            self.redis_url,
            data=payload,
            headers={
                "Authorization": f"Bearer {self.redis_token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(req, timeout=self.timeout) as resp:
                data = json.load(resp)
        except (HTTPError, URLError, OSError, json.JSONDecodeError, TimeoutError) as exc:
            raise StoreUnavailableError("Unable to reach Upstash Redis.") from exc
        if not isinstance(data, dict) or data.get("error"):
            raise StoreUnavailableError("Upstash Redis returned an error.")
        return data.get("result")

    def _hgetall_dict(self, key: str) -> dict[str, str]:
        raw = self._cmd("HGETALL", key)
        if not raw:
            return {}
        if isinstance(raw, dict):
            return {str(k): str(v) for k, v in raw.items()}
        if isinstance(raw, list):
            out: dict[str, str] = {}
            for i in range(0, len(raw) - 1, 2):
                out[str(raw[i])] = str(raw[i + 1])
            return out
        raise StoreUnavailableError("Unexpected HGETALL response format.")

    def _full_pool(self) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
        raw_custom = self._hgetall_dict(self.custom_key)
        combined: list[dict[str, Any]] = [
            {**e, "source": "built-in", "created_at": ""} for e in self.base_pool
        ]
        by_id: dict[str, dict[str, Any]] = {e["id"]: e for e in combined}
        custom_items: list[dict[str, Any]] = []
        for raw_val in raw_custom.values():
            try:
                parsed = json.loads(raw_val)
                if not isinstance(parsed, dict) or "id" not in parsed:
                    continue
                en_s = str(parsed.get("en", "") or "")
                bn_s = str(parsed.get("bn", "") or "")
                text_s = str(parsed.get("text", "") or "")
                if text_s and not (en_s or bn_s):
                    lang = detect_language(text_s)
                    en_s = text_s if lang == "en" else ""
                    bn_s = text_s if lang == "bn" else ""
                elif en_s and bn_s:
                    lang = "both"
                else:
                    lang = "bn" if bn_s else "en"
                    text_s = bn_s or en_s
                custom_items.append(
                    {
                        "id": str(parsed["id"]),
                        "en": en_s,
                        "bn": bn_s,
                        "text": text_s,
                        "lang": lang,
                        "source": "custom",
                        "created_at": str(parsed.get("created_at", "")),
                    }
                )
            except json.JSONDecodeError:
                continue
        custom_items.sort(key=lambda x: (x["created_at"], x["id"]))
        for item in custom_items:
            combined.append(item)
            by_id[item["id"]] = item
        return combined, by_id

    def ping(self) -> bool:
        try:
            return self._cmd("PING") == "PONG"
        except StoreUnavailableError:
            return False

    def get_status(self) -> dict[str, Any]:
        active = self._cmd("HGET", self.state_key, "active") or "off"
        updated_at = self._cmd("HGET", self.state_key, "updated_at") or ""
        return {"active": active == "on", "updated_at": str(updated_at)}

    def set_power(self, power: str) -> dict[str, Any]:
        if power not in {"on", "off"}:
            raise ValueError("power must be 'on' or 'off'.")
        ts = _utc_now()
        self._cmd("EVAL", _LUA_SET_POWER, 2, self.state_key, self.activity_key, power, ts)
        return {"active": power == "on", "updated_at": ts}

    def get_session_revoked_before(self) -> int:
        try:
            val = self._cmd("HGET", self.state_key, "session_revoked_before")
            return int(val) if val else 0
        except (ValueError, StoreUnavailableError):
            return 0

    def revoke_sessions_before(self, epoch_seconds: int) -> None:
        ts = _utc_now()
        self._cmd("HSET", self.state_key, "session_revoked_before", str(int(epoch_seconds)))
        ev = json.dumps({"ts": ts, "event": "admin_logout", "detail": "Admin signed out", "lang": ""})
        self._cmd("LPUSH", self.activity_key, ev)
        self._cmd("LTRIM", self.activity_key, 0, 99)

    def pick_preview(self, request_id: str, lang: str) -> dict[str, Any]:
        norm_lang = "bn" if lang == "bn" else "en"
        pool, by_id = self._full_pool()
        candidates = _order_candidates(pool, norm_lang)

        args: list[Any] = [request_id, norm_lang, _utc_now(), len(candidates)]
        for item in candidates:
            args.extend([item["id"], hash_text(item.get("en", "")), hash_text(item.get("bn", ""))])

        res = self._cmd("EVAL", _LUA_PICK, 2, self.state_key, self.activity_key, *args)
        if not isinstance(res, list) or len(res) != 2:
            raise StoreUnavailableError("Unexpected Lua pick response.")
        status, eid = str(res[0]), str(res[1])
        if status == "off":
            return {"status": "off"}
        if status == "empty":
            return {"status": "empty"}
        item = by_id.get(eid)
        if item is None:
            return {"status": "empty"}
        return _format_entry_response(status, item)

    def record_event(
        self,
        event_type: str,
        *,
        dedup_key: str = "",
        lang: str = "",
        detail: str = "",
    ) -> bool:
        norm_lang = lang if lang in {"en", "bn"} else ""
        res = self._cmd(
            "EVAL",
            _LUA_RECORD_EVENT,
            2,
            self.state_key,
            self.activity_key,
            event_type,
            dedup_key,
            norm_lang,
            detail or event_type,
            _utc_now(),
        )
        return int(res or 0) == 1

    def check_rate_limit(self, bucket: str, max_requests: int, window_seconds: int) -> tuple[bool, int]:
        res = self._cmd("EVAL", _LUA_RATE_LIMIT, 1, f"{self.rl_prefix}{bucket}", max_requests, window_seconds)
        if not isinstance(res, list) or len(res) != 2:
            raise StoreUnavailableError("Unexpected rate limit response.")
        return int(res[0]) == 1, int(res[1])

    def get_dashboard(self) -> dict[str, Any]:
        state = self._hgetall_dict(self.state_key)
        pool, _ = self._full_pool()
        raw_activity = self._cmd("LRANGE", self.activity_key, 0, 39) or []

        used_ids: dict[str, str] = {}
        used_en_hashes: set[str] = set()
        used_bn_hashes: set[str] = set()
        for k, v in state.items():
            if k.startswith("used:"):
                used_ids[k[5:]] = v
            elif k.startswith("used_en:"):
                used_en_hashes.add(k[8:])
            elif k.startswith("used_bn:"):
                used_bn_hashes.add(k[8:])

        inventory = []
        remaining = 0
        for item in pool:
            eid = item["id"]
            issued_at = used_ids.get(eid, "")
            eh = hash_text(item.get("en", ""))
            bh = hash_text(item.get("bn", ""))
            dup_blocked = (
                not issued_at
                and ((eh and eh in used_en_hashes) or (bh and bh in used_bn_hashes))
            )
            status = "issued" if issued_at else ("duplicate" if dup_blocked else "available")
            if status == "available":
                remaining += 1
            inventory.append(
                {
                    "id": eid,
                    "en": item.get("en", ""),
                    "bn": item.get("bn", ""),
                    "text": item.get("text", ""),
                    "entry_lang": item.get("lang", "both"),
                    "source": item["source"],
                    "status": status,
                    "issued_at": issued_at,
                    "lang": "",
                }
            )

        activity: list[dict[str, str]] = []
        for raw_ev in raw_activity:
            try:
                ev = json.loads(raw_ev)
                if isinstance(ev, dict):
                    activity.append(
                        {
                            "ts": str(ev.get("ts", "")),
                            "event": str(ev.get("event", "")),
                            "detail": str(ev.get("detail", "")),
                            "lang": str(ev.get("lang", "")),
                        }
                    )
            except (TypeError, json.JSONDecodeError):
                continue

        def _stat(name: str) -> int:
            try:
                return int(state.get(f"stat:{name}", "0"))
            except ValueError:
                return 0

        return {
            "active": state.get("active", "off") == "on",
            "updated_at": state.get("updated_at", ""),
            "backend": self.backend_name,
            "campaign_id": self.campaign_id,
            "stats": {
                "preview_requests": _stat("preview_requests"),
                "drafts_issued": _stat("drafts_issued"),
                "remaining_drafts": remaining,
                "total_inventory": len(pool),
                "clipboard_success": _stat("clipboard_success"),
                "redirects": _stat("redirects"),
                "exhausted_hits": _stat("exhausted_hits"),
                "lang_en": _stat("lang_en"),
                "lang_bn": _stat("lang_bn"),
                "lang_switch_en": _stat("lang_switch_en"),
                "lang_switch_bn": _stat("lang_switch_bn"),
            },
            "exhausted": bool(pool) and remaining == 0,
            "activity": activity,
            "inventory": inventory,
        }

    def add_custom_starter(self, entry: dict[str, Any]) -> dict[str, str]:
        cleaned = validate_starter_entry(entry, enforce_neutral=True)
        en_norm = normalize_text(cleaned["en"]) if cleaned["en"] else ""
        bn_norm = normalize_text(cleaned["bn"]) if cleaned["bn"] else ""
        eh = hash_text(cleaned["en"])
        bh = hash_text(cleaned["bn"])
        state = self._hgetall_dict(self.state_key)
        pool, _ = self._full_pool()

        for existing in pool:
            if existing["id"] == cleaned["id"]:
                raise DuplicateStarterError(f"ID '{cleaned['id']}' already exists.")
            if en_norm and existing.get("en") and normalize_text(existing["en"]) == en_norm:
                raise DuplicateStarterError("An entry with identical English text already exists.")
            if bn_norm and existing.get("bn") and normalize_text(existing["bn"]) == bn_norm:
                raise DuplicateStarterError("An entry with identical Bengali text already exists.")

        if (eh and f"used_en:{eh}" in state) or (bh and f"used_bn:{bh}" in state):
            raise DuplicateStarterError("Text matches a previously issued draft and cannot be added.")

        ts = _utc_now()
        payload = json.dumps({**cleaned, "created_at": ts}, ensure_ascii=False)
        inserted = self._cmd("HSETNX", self.custom_key, cleaned["id"], payload)
        if int(inserted or 0) == 0:
            raise DuplicateStarterError(f"ID '{cleaned['id']}' already exists.")

        ev = json.dumps({"ts": ts, "event": "starter_added", "detail": cleaned["id"], "lang": ""})
        self._cmd("LPUSH", self.activity_key, ev)
        self._cmd("LTRIM", self.activity_key, 0, 99)
        return cleaned

    def delete_custom_starter(self, entry_id: str) -> None:
        raw = self._cmd("HGET", self.custom_key, entry_id)
        if not raw:
            raise KeyError("Custom starter not found.")
        if self._cmd("HEXISTS", self.state_key, f"used:{entry_id}"):
            raise StarterInUseError("Issued starters cannot be deleted so usage history stays intact.")
        self._cmd("HDEL", self.custom_key, entry_id)
        ev = json.dumps({"ts": _utc_now(), "event": "starter_removed", "detail": entry_id, "lang": ""})
        self._cmd("LPUSH", self.activity_key, ev)
        self._cmd("LTRIM", self.activity_key, 0, 99)


def create_store(settings: Settings, base_pool: list[dict[str, str]]) -> SQLiteStore | UpstashRedisStore:
    """Instantiate the appropriate persistent store backend."""
    if settings.use_redis:
        return UpstashRedisStore(
            redis_url=settings.redis_url,
            redis_token=settings.redis_token,
            campaign_id=settings.campaign_id,
            base_pool=base_pool,
        )
    return SQLiteStore(
        db_path=settings.local_db_path,
        campaign_id=settings.campaign_id,
        base_pool=base_pool,
    )
