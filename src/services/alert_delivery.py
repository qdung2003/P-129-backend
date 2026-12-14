"""Single-host notification outbox. Configure via process environment."""
import asyncio
import hashlib
import json
import logging
import os
import re
import smtplib
import sqlite3
import ssl
import tempfile
import time
import uuid
from contextlib import contextmanager
from email.message import EmailMessage
from pathlib import Path

import httpx

from src.services.email_template import render

log = logging.getLogger(__name__)
LEVELS = {"trung_binh": "Trung bình", "cao": "Cao", "khan_cap": "Khẩn cấp"}
RANK = {key: i for i, key in enumerate(LEVELS, 1)}


def mode():
    return os.getenv("ALERT_MODE", "off")


def _alert_root():
    root = Path(os.getenv("ALERT_DIR", str(Path.home() / ".p129-alerts")))
    try:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        return root
    except OSError as exc:
        fallback = Path(tempfile.gettempdir()) / "p129-alerts"
        fallback.mkdir(mode=0o700, parents=True, exist_ok=True)
        log.warning("ALERT_DIR unusable (%s: %s), using %s", root, exc, fallback)
        return fallback


@contextmanager
def database():
    db = sqlite3.connect(_alert_root() / ("live.db" if mode() == "live" else "demo.db"))
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS episodes(
                apt TEXT PRIMARY KEY, uid TEXT, last REAL, peak INTEGER, incident INTEGER)""")
            db.execute("""CREATE TABLE IF NOT EXISTS jobs(
                id TEXT PRIMARY KEY, episode TEXT, event TEXT, target TEXT, channel TEXT,
                body TEXT, state TEXT, attempts INTEGER DEFAULT 0, due REAL DEFAULT 0,
                UNIQUE(episode,event,target,channel))""")
            db.execute("BEGIN IMMEDIATE")
            if "snapshot" not in {r["name"] for r in db.execute("PRAGMA table_info(jobs)")}:
                db.execute("ALTER TABLE jobs ADD COLUMN snapshot TEXT")
            yield db
    finally:
        db.close()


def recipients():
    path = os.getenv("ALERT_CONTACTS")
    if path:
        file = Path(path)
        if not file.is_file():
            log.error("ALERT_CONTACTS missing: %s", file)
            return {}
        return json.loads(file.read_text(encoding="utf-8-sig"))
    if mode() == "live":
        raise ValueError("ALERT_CONTACTS required")
    return {"bql-demo": {"role": "admin", "email": "bql@example.invalid", "push": "bql-demo"},
            "resident-demo": {"role": "user", "apt": "2", "email": "resident@example.invalid", "push": "apt2-demo"}}


def destination(person, channel):
    identity = [person.get("role"), str(person.get("apt")), person[channel]]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def record(apt, level, stamp, gap, incident=None, overdue=False, reading=None):
    apt = str(apt).strip()
    with database() as db:
        row = db.execute("SELECT * FROM episodes WHERE apt=?", (apt,)).fetchone()
        if overdue:
            if not incident:
                return
            prior = db.execute("SELECT episode FROM jobs WHERE event=?", (f"overdue-{incident}",)).fetchone()
            if prior:
                return
            uid = row["uid"] if row and row["incident"] == incident else uuid.uuid4().hex
            event = f"overdue-{incident}"
            label = "Quá hạn duyệt"
        else:
            if row and stamp <= row["last"]:
                return
            if level == "close":
                db.execute("UPDATE episodes SET peak=0,last=?,incident=NULL WHERE apt=?", (stamp, apt))
                return
            active = row and row["peak"] and stamp - row["last"] <= gap
            rank = RANK.get(level, 0)
            if not active and not rank:
                return
            uid = row["uid"] if active else uuid.uuid4().hex
            peak = row["peak"] if active else 0
            db.execute("INSERT OR REPLACE INTO episodes VALUES(?,?,?,?,?)",
                       (apt, uid, stamp, max(rank, peak), incident or (row["incident"] if active else None)))
            if rank <= peak:
                return
            event, label = level, LEVELS[level]
        body = f"SentinelIoT · {label} · Vị trí {apt} · Đợt {uid[:10]}"
        if incident:
            body += f" · Sự cố #{incident}"
        body += ". Mở Dashboard để xem trạng thái mới nhất."
        for person in recipients().values():
            resident = (person.get("role") == "user" and apt.isdecimal() and int(apt) > 0
                        and str(person.get("apt")) == apt)
            if person.get("role") != "admin" and (overdue or not resident):
                continue
            for channel in ("email", "push"):
                if person.get(channel):
                    snapshot = None
                    if channel == "email":
                        snapshot = json.dumps({
                            "event": event, "uid": uid, "apt": apt, "stamp": stamp,
                            "incident": incident, "role": person["role"],
                            "reading": {k: v for k, v in (reading or {}).items()
                                        if k in ("nhiet_do_C", "khoi_ppm", "gas_pct_lel", "muc_nuoc_cm")},
                        }, default=str)
                    db.execute("""INSERT OR IGNORE INTO jobs
                        (id,episode,event,target,channel,body,state,snapshot) VALUES(?,?,?,?,?,?,'queued',?)""",
                               (uuid.uuid4().hex, uid, event, destination(person, channel), channel, body, snapshot))


async def notify(apt, level, moment, gap, incident=None, overdue=False, reading=None):
    if mode() not in ("demo", "live"):
        return
    try:
        await asyncio.to_thread(record, apt, level, moment.timestamp(), gap, incident, overdue, reading)
    except Exception as exc:
        log.error("Alert enqueue failed: %s: %s", type(exc).__name__, exc)


def _send_brevo(msg, address):
    key = os.environ["BREVO_API_KEY"].strip()
    sender = os.environ["ALERT_EMAIL_FROM"].strip()
    if not key or not sender:
        raise ValueError("Missing Brevo API key or sender")
    payload = {
        "sender": {"email": sender, "name": "SentinelIoT"},
        "to": [{"email": address}],
        "subject": str(msg["Subject"]),
        "textContent": msg.get_body(preferencelist=("plain",)).get_content(),
    }
    html = msg.get_body(preferencelist=("html",))
    if html is not None:
        payload["htmlContent"] = html.get_content()
    response = httpx.post(
        "https://api.brevo.com/v3/smtp/email",
        headers={"api-key": key, "accept": "application/json"},
        json=payload,
        timeout=15,
    )
    if response.status_code != 201:
        log.warning("Brevo HTTP %s", response.status_code)
        raise RuntimeError("Brevo request rejected")
    if not response.json().get("messageId"):
        raise RuntimeError("Missing Brevo messageId")


def send(job):
    address = next(person[job["channel"]] for person in recipients().values()
                   if person.get(job["channel"]) and destination(person, job["channel"]) == job["target"])
    if job["channel"] == "email":
        msg = EmailMessage()
        if job["snapshot"]:
            subject, plain, html = render(json.loads(job["snapshot"]), os.getenv("ALERT_DASHBOARD_URL", ""))
            msg["Subject"] = subject
            msg.set_content(plain)
            msg.add_alternative(html, subtype="html")
        else:
            msg["Subject"] = "SentinelIoT | Cảnh báo"
            msg.set_content(job["body"])
        provider = os.getenv("ALERT_EMAIL_PROVIDER", "smtp").strip().lower()
        if provider == "gas":
            from src.services.apps_script_mail import send_google

            send_google(msg, address, job["id"])
            return
        if provider == "brevo":
            _send_brevo(msg, address)
            return
        if provider != "smtp":
            raise ValueError("Invalid ALERT_EMAIL_PROVIDER")
        msg["From"] = os.environ["ALERT_SMTP_FROM"]
        msg["To"] = address

        with smtplib.SMTP_SSL(os.environ["ALERT_SMTP_HOST"], 465, timeout=10,
                              context=ssl.create_default_context()) as smtp:
            smtp.login(os.environ["ALERT_SMTP_USER"], os.environ["ALERT_SMTP_PASSWORD"])
            smtp.send_message(msg)
    else:
        base = os.environ["ALERT_NTFY_URL"].rstrip("/")
        if not base.startswith("https://") or not re.fullmatch(r"[A-Za-z0-9_-]+", address):
            raise ValueError("Invalid push destination")
        httpx.post(base + "/" + address, content=job["body"].encode(), timeout=10,
                   headers={"Authorization": "Bearer " + os.environ["ALERT_NTFY_TOKEN"]}).raise_for_status()


def deliver_one():
    with database() as db:
        job = db.execute("""SELECT * FROM jobs WHERE state IN ('queued','retry','sending')
            AND due<=? ORDER BY rowid LIMIT 1""", (time.time(),)).fetchone()
        if not job:
            return False
        db.execute("UPDATE jobs SET state='sending',attempts=attempts+1,due=? WHERE id=?",
                   (time.time()+180, job["id"]))
    state = "simulated"
    try:
        if mode() == "live":
            send(job)
            state = "sent"
    except Exception as exc:
        state = "failed" if job["attempts"] >= 2 else "retry"
        log.warning("Alert %s: %s", job["id"], type(exc).__name__)
    with database() as db:
        db.execute("UPDATE jobs SET state=?,due=? WHERE id=?",
                   (state, time.time()+10*(job["attempts"]+1), job["id"]))
    log.info("Alert %s %s %s", job["event"], job["channel"], state)
    return True


async def worker(stop):
    while not stop.is_set() and mode() in ("demo", "live"):
        try:
            if await asyncio.to_thread(deliver_one):
                continue
        except Exception as exc:
            log.error("Alert worker: %s", type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(), 1)
        except TimeoutError:
            pass
