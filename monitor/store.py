"""将房源现价、待发通知和拉取进度写入同一个事务。"""

import hashlib
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime
from typing import Iterable

from .model import BEIJING, DAY_TARGET, MAX_YUAN, MIN_YUAN, Listing, Settings, is_day

SCHEMA = """
CREATE TABLE IF NOT EXISTS listing (
  city TEXT NOT NULL, listing_id TEXT NOT NULL, stamp REAL NOT NULL,
  price_yuan INTEGER NOT NULL, title TEXT NOT NULL, district TEXT NOT NULL, url TEXT NOT NULL,
  PRIMARY KEY(city,listing_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS alert (
  id INTEGER PRIMARY KEY, city TEXT NOT NULL, listing_id TEXT NOT NULL, stamp REAL NOT NULL,
  old_yuan INTEGER NOT NULL, price_yuan INTEGER NOT NULL, title TEXT NOT NULL,
  district TEXT NOT NULL, url TEXT NOT NULL, changed_at REAL, received_at REAL NOT NULL,
  daytime INTEGER NOT NULL,
  UNIQUE(city,listing_id,stamp)
);
CREATE TABLE IF NOT EXISTS delivery (
  alert_id INTEGER NOT NULL, channel TEXT NOT NULL, sent_at REAL,
  attempts INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '',
  PRIMARY KEY(alert_id,channel)
);
CREATE INDEX IF NOT EXISTS pending ON delivery(channel,alert_id) WHERE sent_at IS NULL;
CREATE VIEW IF NOT EXISTS report AS
  SELECT a.*, w.sent_at AS wx_at, d.sent_at AS ding_at,
         w.alert_id IS NOT NULL AS wx, d.alert_id IS NOT NULL AS ding,
         w.error AS wx_error, d.error AS ding_error,
         CASE WHEN w.alert_id IS NULL THEN d.sent_at
              WHEN d.alert_id IS NULL THEN w.sent_at
              ELSE MAX(w.sent_at,d.sent_at) END AS sent_at
  FROM alert a LEFT JOIN delivery w ON w.alert_id=a.id AND w.channel='wx'
               LEFT JOIN delivery d ON d.alert_id=a.id AND d.channel='ding';
CREATE INDEX IF NOT EXISTS recent ON alert(received_at);
CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def get_meta(db, name, default=""):
    row = db.execute("SELECT value FROM meta WHERE name=?", (name,)).fetchone()
    return row[0] if row else default


def set_meta(db, name, value):
    db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (name, str(value)))


class Store:
    def __init__(self, cfg: Settings):
        cfg.data.mkdir(exist_ok=True, parents=True)
        self.cfg = cfg
        self.path = cfg.data / ("city-" + hashlib.sha256(cfg.city.encode()).hexdigest()[:16] + ".sqlite3")
        self.channels = [k for k, url in (("wx", cfg.webhook), ("ding", cfg.ding_url)) if url]
        self.key = "cursor_" + hashlib.sha256(
            repr((cfg.feed_url, cfg.city, cfg.districts)).encode()
        ).hexdigest()
        with self.open() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    @contextmanager
    def open(self, write=False):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        try:
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def cursor(self):
        with self.open() as db:
            return get_meta(db, self.key)

    def record_error(self, key: str, message: str):
        with self.open(write=True) as db:
            set_meta(db, key + "_error", message)

    def ingest(self, items: Iterable[Listing], source: str, *, cursor=None, received_at=None):
        received_at = received_at or time.time()
        result = dict(received=0, updated=0, drops=0, skipped=0)
        with self.open(write=True) as db:
            for item in items:
                result["received"] += 1
                if self.cfg.city and self.cfg.city != item.city:
                    result["skipped"] += 1
                    continue
                ident = (item.city, item.listing_id)
                previous = db.execute(
                    "SELECT * FROM listing WHERE city=? AND listing_id=?", ident
                ).fetchone()
                district = item.district or (previous["district"] if previous else "")
                if self.cfg.districts and district not in self.cfg.districts:
                    result["skipped"] += 1
                    continue
                stamp = item.stamp
                latest = previous is None or stamp > previous["stamp"]
                if previous and previous["stamp"] == stamp and previous["price_yuan"] != item.price_yuan:
                    raise ValueError("同一房源在同一时间出现多个现价，请提高时间精度。")
                title = item.title or (previous["title"] if previous else "")
                url = item.url or (previous["url"] if previous else "")
                if latest:
                    db.execute(
                        "INSERT OR REPLACE INTO listing VALUES (?,?,?,?,?,?,?)",
                        (*ident, stamp, item.price_yuan, title, district, url),
                    )
                    result["updated"] += 1
                # 有明确调价前后价格时可补发迟到的事件，旧快照不能回滚现价。
                old = item.old_yuan
                if old is None and previous and latest:
                    old = previous["price_yuan"]
                added = 0
                if old and MIN_YUAN <= item.price_yuan <= MAX_YUAN and old > item.price_yuan:
                    insert = db.execute(
                        """INSERT INTO alert
                        (city,listing_id,stamp,old_yuan,price_yuan,title,district,url,changed_at,received_at,daytime)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(city,listing_id,stamp) DO NOTHING""",
                        (*ident, stamp, old, item.price_yuan, title, district, url,
                         stamp if item.changed_at else None, received_at, int(is_day(stamp))),
                    )
                    added = insert.rowcount
                    if added:
                        db.executemany(
                            "INSERT INTO delivery(alert_id,channel) VALUES (?,?)",
                            [(insert.lastrowid, channel) for channel in self.channels],
                        )
                    result["drops"] += added
                if not added and not latest:
                    result["skipped"] += 1
            if cursor is not None:
                set_meta(db, self.key, cursor)
            set_meta(db, source + "_error", "")
            set_meta(db, source + "_ok", received_at)
            if result["received"]:
                set_meta(db, "last_input", received_at)
                set_meta(db, "last_size", result["received"])
        return result

    def reserve(self, channel, now):
        # 每个渠道仅一个工作线程，预约时间落盘，进程重启后仍然限速。
        key = channel + "_ready_at"
        with self.open() as db:
            until = float(get_meta(db, key, "0"))
            if now < until:
                return [], until - now
            rows = db.execute(
                """SELECT a.*, d.attempts FROM delivery d JOIN alert a ON a.id=d.alert_id
                WHERE d.channel=? AND d.sent_at IS NULL ORDER BY d.alert_id LIMIT 50""",
                (channel,),
            ).fetchall()
            if rows:
                set_meta(db, key, now + 3.1)
            return [dict(row) for row in rows], 0

    def finish(self, channel, rows, now, error=""):
        with self.open(write=True) as db:
            db.executemany(
                "UPDATE delivery SET sent_at=?, attempts=attempts+1, error=? WHERE alert_id=? AND channel=?",
                [(None if error else now, error, row["id"], channel) for row in rows],
            )
            set_meta(db, channel + "_error", error)
            if error:
                delay = min(60, 3.1 * 2 ** min(rows[0]["attempts"], 5))
                set_meta(db, channel + "_ready_at", now + delay)
            else:
                set_meta(db, channel + "_last_sent", now)

    def summary(self, now=None):
        now = now or time.time()
        start = datetime.fromtimestamp(now, BEIJING).replace(
            hour=0, minute=0, second=0, microsecond=0
        ).timestamp()
        with self.open() as db:
            db.execute("BEGIN")
            meta = {r[0]:r[1] for r in db.execute("SELECT * FROM meta WHERE name NOT LIKE 'cursor_%'")}
            count = db.execute("SELECT COUNT(*) FROM listing").fetchone()[0]
            pending, oldest = db.execute(
                """SELECT COUNT(*),MIN(received_at) FROM alert WHERE id IN
                   (SELECT alert_id FROM delivery WHERE sent_at IS NULL)"""
            ).fetchone()
            today, accepted, measured, on_time = db.execute(
                """SELECT COUNT(*),COUNT(sent_at),
                    COUNT(CASE WHEN daytime AND changed_at IS NOT NULL AND (wx OR ding) THEN 1 END),
                    COUNT(CASE WHEN daytime AND sent_at-changed_at<=? THEN 1 END)
                   FROM report WHERE received_at>=?""", (DAY_TARGET, start)
            ).fetchone()
        return dict(
            now=now, day=is_day(now), total=count, today=today, accepted=accepted,
            measured=measured, on_time=on_time, pending=pending, oldest=oldest,
            city=self.cfg.city, districts=self.cfg.districts, webhook=bool(self.cfg.webhook),
            ding=bool(self.cfg.ding_url), signed=bool(self.cfg.ding_secret), push=bool(self.cfg.push_token), feed=bool(self.cfg.feed_url),
            day_seconds=self.cfg.day_seconds, night_seconds=self.cfg.night_seconds,
            meta=meta,
        )

    def hourly_drops(self, now: float) -> list[int]:
        start = (int(now) // 3600 - 23) * 3600
        counts = [0] * 24
        with self.open() as db:
            for hour, count in db.execute(
                """SELECT CAST((received_at-?)/3600 AS INTEGER), COUNT(*) FROM alert
                   WHERE received_at>=? AND received_at<=? GROUP BY 1""", (start,start,now)
            ):
                counts[hour] = count
        return counts

    def alerts(self, page: int, query: str, state: str):
        where = " WHERE 1"
        args = []
        if query:
            where += " AND instr(city||district||title||listing_id,?)>0"
            args.append(query)
        if state == "pending":
            where += " AND sent_at IS NULL AND (wx OR ding)"
        elif state == "sent":
            where += " AND sent_at IS NOT NULL"
        elif state == "late":
            where += " AND (wx OR ding) AND daytime AND COALESCE(sent_at,?)-changed_at>?"
            args += [time.time(), DAY_TARGET]
        with self.open() as db:
            db.execute("BEGIN")
            count = db.execute("SELECT COUNT(*) FROM report" + where, args).fetchone()[0]
            rows = db.execute("SELECT * FROM report" + where + " ORDER BY id DESC LIMIT 20 OFFSET ?",
                              [*args, (page-1)*20]).fetchall()
            return dict(count=count, items=[dict(row) for row in rows])

    def listings(self, page: int, query: str):
        where = " WHERE instr(city||district||title||listing_id,?)>0" if query else ""
        args = [query] if query else []
        with self.open() as db:
            db.execute("BEGIN")
            count = db.execute("SELECT COUNT(*) FROM listing" + where, args).fetchone()[0]
            rows = db.execute(
                "SELECT * FROM listing" + where + " ORDER BY stamp DESC, listing_id LIMIT 20 OFFSET ?",
                [*args, (page-1)*20],
            ).fetchall()
            return dict(count=count, items=[dict(row) for row in rows])
