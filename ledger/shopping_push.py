"""Deliver opt-in, content-free shopping alerts through Apple's certificate-based APNs API."""

import asyncio
import logging
import os
import sqlite3
import ssl
import time
from contextlib import asynccontextmanager, closing, suppress
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StringConstraints

from ledger.auth import COOKIE, digest
from ledger.shopping import shopping_reader, shopping_writer
from ledger.storage import connection, open_db

router = APIRouter(prefix="/api/shopping")
log = logging.getLogger(__name__)


class Device(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: Annotated[str, StringConstraints(min_length=32, max_length=256, pattern=r"^([0-9a-f]{2})+$")]


@router.get("/device")
def push_status(request: Request, user=Depends(shopping_reader)):
    return {"enabled": request.app.state.shopping_push_enabled}


@router.post("/device")
def register_device(payload: Device, request: Request, user=Depends(shopping_writer), db=Depends(connection)):
    if not request.app.state.shopping_push_enabled:
        raise HTTPException(503, "이 서버에서는 아직 iPhone 푸시 알림을 사용할 수 없습니다.")
    session = digest(request.cookies[COOKIE])
    with db:
        # Unlink a previous registration's pending alerts on a shared or signed-out phone.
        db.execute("DELETE FROM shopping_push_devices WHERE token=? AND session_digest!=?", (payload.token, session))
        db.execute("INSERT OR IGNORE INTO shopping_push_devices(token,session_digest) VALUES(?,?)", (payload.token, session))
    return {}


def drain_pushes(path, deliver, clock=time.time, stopping=None):
    """Claim one row at a time. Network I/O never holds the ledger's write lock."""
    with closing(open_db(path)) as db:
        for _ in range(32):
            if stopping and stopping():
                return
            now = int(clock())
            with db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("""
                    SELECT q.item_id,q.token,d.session_digest,EXISTS(
                        SELECT 1 FROM sessions s
                        JOIN users u ON u.id=s.user_id
                        JOIN shopping_notifications n ON n.recipient_id=u.id AND n.household_id=u.household_id
                        JOIN shopping_items i ON i.id=n.item_id AND i.household_id=n.household_id
                        WHERE s.digest=d.session_digest AND s.expires_at>? AND n.item_id=q.item_id
                        AND n.read_at IS NULL AND i.purchased_at IS NULL
                        AND NOT EXISTS (SELECT 1 FROM revoked_members r WHERE r.user_id=u.id)
                        AND NOT EXISTS (SELECT 1 FROM personal_sessions p WHERE p.digest=s.digest)
                    ) AS eligible
                    FROM shopping_push_deliveries q JOIN shopping_push_devices d ON d.token=q.token
                    WHERE q.retry_at<=? ORDER BY q.retry_at,q.rowid LIMIT 1
                """, (now, now)).fetchone()
                if row is None:
                    return
                key = (row["item_id"], row["token"])
                if not row["eligible"]:
                    db.execute("DELETE FROM shopping_push_deliveries WHERE item_id=? AND token=?", key)
                    continue
                db.execute("UPDATE shopping_push_deliveries SET retry_at=? WHERE item_id=? AND token=?", (now + 90, *key))
            result = deliver(row["token"], row["item_id"])
            with db:
                if result == "invalid":
                    db.execute("DELETE FROM shopping_push_devices WHERE token=? AND session_digest=?",
                               (row["token"], row["session_digest"]))
                elif result == "sent":
                    db.execute("DELETE FROM shopping_push_deliveries WHERE item_id=? AND token=? AND retry_at=?",
                               (*key, now + 90))


def send_alert(client, topic, token, item_id):
    import httpx

    try:
        response = client.post("/3/device/" + token, headers={
            "apns-topic": topic, "apns-push-type": "alert", "apns-collapse-id": item_id,
            "apns-expiration": str(int(time.time()) + 3600),
        }, json={"aps": {"alert": {"title": "가족 장보기", "body": "가족이 살 물건을 추가했어요."},
                         "sound": "default"}})
    except httpx.RequestError:
        return "retry"
    if response.status_code == 200:
        return "sent"
    if response.status_code == 410:
        return "invalid"
    if response.status_code == 400:
        try:
            if response.json().get("reason") == "BadDeviceToken":
                return "invalid"
        except (ValueError, AttributeError):
            pass
    # A wrong topic or signing configuration can affect all tokens.
    # Preserve the registration and in-app notice until configuration is corrected.
    log.warning("APNs did not accept a shopping notification (HTTP %s)", response.status_code)
    return "retry"


@asynccontextmanager
async def shopping_push_worker(app):
    cert = os.environ.get("LEDGER_APNS_CERT")
    if not cert:
        yield
        return

    try:
        import httpx

        environment = os.environ.get("LEDGER_APNS_ENV", "production")
        host = {"production": "api.push.apple.com", "sandbox": "api.sandbox.push.apple.com"}[environment]
        context = ssl.create_default_context()
        context.load_cert_chain(cert, os.environ.get("LEDGER_APNS_KEY"))
        client = httpx.Client(base_url="https://" + host, http1=False, http2=True, verify=context,
                              trust_env=False, timeout=6)
    except (OSError, ValueError, KeyError, ImportError):
        log.error("APNs configuration is unavailable. In-app shopping alerts remain active.")
        yield
        return

    topic = os.environ.get("LEDGER_APNS_TOPIC", "org.familyledger.ios")
    with client:
        app.state.shopping_push_enabled = True

        def deliver(token, item_id):
            return send_alert(client, topic, token, item_id)

        stop = asyncio.Event()

        async def run():
            while not stop.is_set():
                try:
                    await asyncio.to_thread(drain_pushes, app.state.db_path, deliver, stopping=stop.is_set)
                except sqlite3.Error:
                    log.exception("Shopping notification queue could not be read")
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=5)

        worker = asyncio.create_task(run())
        try:
            yield
        finally:
            app.state.shopping_push_enabled = False
            stop.set()
            await worker
