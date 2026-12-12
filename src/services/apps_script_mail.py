"""Signed delivery to the SentinelIoT Google Apps Script web app."""
import hashlib
import hmac
import json
import os
import re
import time

import httpx


def send_google(msg, address, job_id):
    url = os.environ["ALERT_GAS_URL"].strip()
    secret = os.environ["ALERT_GAS_SECRET"].strip()
    if not re.fullmatch(r"https://script\.google\.com/macros/s/[\w-]+/exec", url):
        raise ValueError("Invalid ALERT_GAS_URL")
    if not re.fullmatch(r"[0-9a-f]{64}", secret):
        raise ValueError("Invalid ALERT_GAS_SECRET")
    html = msg.get_body(preferencelist=("html",))
    payload = json.dumps({
        "id": job_id,
        "ts": int(time.time()),
        "to": address,
        "subject": str(msg["Subject"]),
        "text": msg.get_body(preferencelist=("plain",)).get_content(),
        "html": html.get_content() if html else "",
    }, separators=(",", ":"))
    signature = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    response = httpx.post(url, json={"payload": payload, "signature": signature},
                          timeout=25, follow_redirects=True)
    if response.status_code != 200 or "application/json" not in response.headers.get("content-type", ""):
        raise RuntimeError(f"Check web app access and URL (HTTP {response.status_code})")
    status = response.json().get("status")
    if status not in ("sent", "duplicate"):
        raise RuntimeError("Gateway: " + str(status)[:25])
    return status
