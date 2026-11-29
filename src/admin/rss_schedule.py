"""Scheduled RSS collection into the administrator's candidate queue."""
from datetime import datetime, timedelta, timezone
from functools import partial
import json
import logging
import re
from threading import Event, Thread
from uuid import uuid4

from . import store
from ..news_36kr import FetchError, http_get, parse_feed, read_feed

BEIJING = timezone(timedelta(hours=8))
DEFAULT = {"enabled": False, "time": "09:00", "timeout": 8, "retries": 1}
LOG = logging.getLogger(__name__)


def settings(db):
    row = db.execute("SELECT payload FROM rss_settings WHERE id=1").fetchone()
    return {**DEFAULT, **json.loads(row[0])} if row else DEFAULT.copy()


def save_settings(db, config):
    enabled, time = config.get("enabled"), config.get("time")
    timeout, retries = config.get("timeout"), config.get("retries")
    if type(enabled) is not bool or not isinstance(time, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", time):
        raise ValueError("Choose a valid collection schedule.")
    if type(timeout) is not int or not 2 <= timeout <= 30 or type(retries) is not int or not 0 <= retries <= 2:
        raise ValueError("Timeout must be 2–30 seconds and retries must be 0–2.")
    db.execute("INSERT INTO rss_settings VALUES (1,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
               (store.encode(config),))
    return config


def recent_runs(db):
    return [dict(row) for row in db.execute("SELECT * FROM rss_runs ORDER BY started DESC LIMIT 30")]


def collect(path, *, scheduled=False, now=None, get=None):
    now = now or datetime.now(BEIJING)
    with store.database(path) as db:
        config = settings(db)
        if scheduled and (not config["enabled"] or now.strftime("%H:%M") < config["time"]):
            return None
        run_id = "daily:" + now.date().isoformat() if scheduled else "manual:" + uuid4().hex
        started = now.isoformat(timespec="microseconds")
        claim = db.execute("""
            INSERT INTO rss_runs (id,started,status) VALUES (?,?,'running')
            ON CONFLICT(id) DO UPDATE SET started=excluded.started
            WHERE rss_runs.status='running' AND rss_runs.started < ?
        """, (run_id, started, (now - timedelta(minutes=10)).isoformat(timespec="microseconds")))
        if claim.rowcount != 1:
            return None

    getter = get or partial(http_get, timeout=config["timeout"], retries=config["retries"])
    try:
        body, _ = read_feed({"feed": {}}, getter)
        rows, fetched = parse_feed(body)
        with store.database(path) as db:
            completed = db.execute("""
                UPDATE rss_runs SET status='success', fetched=?, saved=? WHERE id=? AND started=?
            """, (fetched, len(rows), run_id, started))
            if completed.rowcount != 1:
                return None
            db.executemany("INSERT INTO candidates VALUES (?,?) ON CONFLICT(url) DO UPDATE SET payload=excluded.payload",
                           [(row["url"], store.encode(row)) for row in rows])
        return rows
    except (FetchError, ValueError, OSError) as exc:
        failure = str(exc)
    except Exception:
        LOG.exception("RSS collection failed while saving")
        failure = "Unable to save RSS candidates. See server logs."
    with store.database(path) as db:
        db.execute("UPDATE rss_runs SET status='failed', error=? WHERE id=? AND started=?",
                   (failure, run_id, started))
    raise FetchError(failure)


def start_scheduler(path):
    stop = Event()

    def run():
        while not stop.is_set():
            try:
                collect(path, scheduled=True)
            except FetchError as exc:
                LOG.warning("Scheduled RSS: %s", exc)
            except Exception:
                LOG.exception("Unable to run the RSS schedule")
            stop.wait(30)

    Thread(target=run, daemon=True, name="rss-scheduler").start()
    return stop
