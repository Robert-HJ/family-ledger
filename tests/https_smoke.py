"""Rehearse HTTPS, scheduled backups and isolated recovery with disposable Docker volumes."""

import argparse
import json
import os
import socket
import ssl
import subprocess
import tempfile
import time
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from uuid import uuid4

import httpx


ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "ops/proxy/Caddyfile"
MONTH = "2026-11"
PASSWORD = "synthetic rehearsal password"
DATA_DIR = "/var/lib/family-ledger"
RESTORE_DB = f"{DATA_DIR}/recovery.sqlite3"
BACKUP_DIR = "/backups"
ENTRIES = f"/api/entries?month={MONTH}"
SUMMARY = f"/api/summary?month={MONTH}"
ITEMS = "/api/shopping/items"
NOTICES = "/api/shopping/notifications"


def docker(*args):
    result = subprocess.run(["docker", *args], text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError(result.stderr.strip())
    return result.stdout.strip()


def loopback_ports():
    with ExitStack() as stack:
        sockets = [stack.enter_context(socket.socket()) for _ in range(3)]
        for listener in sockets:
            listener.bind(("127.0.0.1", 0))
        return [listener.getsockname()[1] for listener in sockets]


@contextmanager
def temporary_volume(label):
    volume = docker("volume", "create", f"family-ledger-https-{label}-{uuid4().hex[:12]}")
    try:
        yield volume
    finally:
        docker("volume", "rm", volume)


@contextmanager
def ledger_container(image, volume, port, origin, forwarded_ips, *, backups=None, database=None):
    name = f"{volume}-{uuid4().hex[:8]}"
    extra_args = []
    if backups is not None:
        extra_args += ["--mount", f"type=volume,src={backups},dst={BACKUP_DIR}"]
    if database is not None:
        extra_args += ["-e", f"LEDGER_DB={database}"]
    docker(
        "create", "--name", name,
        "-p", f"127.0.0.1:{port}:8000",
        "--mount", f"type=volume,src={volume},dst={DATA_DIR}",
        "-e", f"LEDGER_PUBLIC_ORIGIN={origin}", "-e", f"FORWARDED_ALLOW_IPS={forwarded_ips}",
        *extra_args, image,
    )
    try:
        docker("start", name)
        yield name
    except Exception:
        print(docker("logs", "--tail", "20", name), flush=True)
        raise
    finally:
        try:
            docker("stop", "--time", "5", name)
        finally:
            docker("rm", "--force", name)


def wait_for_server(client):
    last_response = None
    for _ in range(100):
        try:
            last_response = client.get("/api/me")
            if last_response.status_code == 401:
                return
        except httpx.TransportError:
            pass
        time.sleep(0.1)
    raise RuntimeError(f"HTTPS ledger did not start, last response {last_response}")


def verified_tls(proxy, root_cert):
    for _ in range(100):
        if proxy.poll() is not None:
            raise RuntimeError(f"Caddy exited with status {proxy.returncode}")
        if root_cert.is_file():
            return ssl.create_default_context(cafile=root_cert)
        time.sleep(0.1)
    raise RuntimeError("Caddy did not generate the rehearsal CA")


def login_as(client, label):
    return client.post(
        "/api/auth/login", json={"email": f"{label}@example.test", "password": PASSWORD},
    ).raise_for_status()


def expense(client_id, amount):
    return {
        "client_id": client_id, "kind": "expense", "transaction_date": f"{MONTH}-30",
        "account": "현금", "category": "식비", "amount_krw": amount,
    }


def exercise(owner, member, other, origin, http_origin):
    def register(client, label, **extra):
        response = client.post("/api/auth/register", json={
            "email": f"{label}@example.test", "name": label, "password": PASSWORD, **extra,
        })
        assert response.status_code == 201, response.text

    register(owner, "owner")
    owner.post("/api/auth/logout", json={}).raise_for_status()
    login = login_as(owner, "owner")
    cookie_attributes = login.headers["set-cookie"].lower().split("; ")
    assert {"secure", "httponly", "samesite=lax"}.issubset(cookie_attributes), cookie_attributes
    assert login.headers["cache-control"] == "no-store", login.headers
    assert login.headers["strict-transport-security"] == "max-age=31536000", login.headers

    invited = owner.post("/api/invites", json={})
    invited.raise_for_status()
    register(member, "member", invite_code=invited.json()["code"])
    register(other, "other")
    profile = login.json()
    expected_context = {"X-Ledger-Context": f"{profile['id']}/{profile['household_id']}"}
    assert owner.get("/api/assets/options", headers=expected_context).status_code == 200
    stale_view = other.get("/api/assets/options", headers=expected_context)
    assert stale_view.status_code == 409, stale_view
    assert stale_view.headers.get("X-Ledger-Context-Changed") == "1", stale_view.headers
    fields = expense("https-rehearsal", 13000)
    denied = owner.post("/api/entries", json=fields, headers={"origin": "https://other.example.test"})
    assert denied.status_code == 403 and "access-control-allow-origin" not in denied.headers, denied
    accepted = owner.post("/api/entries", json=fields, headers={"origin": origin})
    assert accepted.status_code == 201, accepted.text
    assert other.get(f"/api/entries?month={MONTH}").json() == []
    assert member.get(f"/api/entries?month={MONTH}").json()[0]["id"] == accepted.json()["id"]

    redirected = owner.get("/tools", headers={
        "x-forwarded-proto": "http", "x-forwarded-host": "wrong.example.test",
    })
    assert redirected.status_code == 307 and redirected.headers["location"] == origin + "/tools/", redirected.headers
    read = owner.get(http_origin + f"/api/summary?month={MONTH}")
    assert read.status_code == 308 and read.headers["location"] == origin + f"/api/summary?month={MONTH}", read.headers
    assert "cookie" not in read.request.headers, "Secure cookies must stay off HTTP"
    blocked = owner.post(http_origin + "/api/entries", json=fields | {"client_id": "plain-http"})
    assert blocked.status_code == 403 and blocked.text == "HTTPS required", blocked
    assert owner.get(f"/api/summary?month={MONTH}").json()["transaction_count"] == 1
    return accepted.json()["id"]


def assert_ledger(client, entry_ids, net_expense):
    entries = client.get(ENTRIES).raise_for_status().json()
    assert {entry["id"] for entry in entries} == entry_ids, entries
    summary = client.get(SUMMARY).raise_for_status().json()
    assert summary["transaction_count"] == len(entry_ids), summary
    assert summary["net_expense_krw"] == net_expense, summary
    return {key: summary[key] for key in ("transaction_count", "net_expense_krw")}


def add_shopping_item(owner, client_id, name):
    list_name = "주간 장보기"
    response = owner.post(ITEMS, json={"client_id": client_id, "name": name, "list_name": list_name})
    assert response.status_code == 201, response.text
    item = response.json()
    assert item == {"id": item["id"], "name": name, "list_name": list_name}, item
    return item


def assert_shopping(owner, member, other, active_items, member_notices):
    assert other.get(ITEMS).raise_for_status().json() == {"items": []}
    assert other.get(NOTICES).raise_for_status().json() == {"notifications": []}
    item_id = active_items[0]["id"]
    denied = other.post(f"{ITEMS}/{item_id}/purchase", json={})
    assert denied.status_code == 404, denied.text
    if member_notices:
        other.post(f"{NOTICES}/read", json={
            "item_ids": [notice["item_id"] for notice in member_notices],
        }).raise_for_status()

    expected_items = sorted(active_items, key=lambda item: item["id"])
    for client in (owner, member):
        items = client.get(ITEMS).raise_for_status().json()["items"]
        assert sorted(items, key=lambda item: item["id"]) == expected_items, items
    author_notices = owner.get(NOTICES).raise_for_status().json()["notifications"]
    assert author_notices == [], author_notices
    notices = member.get(NOTICES).raise_for_status().json()["notifications"]
    assert notices == member_notices, notices
    return {"active_item_count": len(items), "member_unread_count": len(notices)}


def rehearse_backup(image, backend_port, origin, http_origin, forwarded_ips, tls):
    with ExitStack() as stack:
        live_volume, backups, recovery_volume = [
            stack.enter_context(temporary_volume(label)) for label in ("live", "backups", "recovery")
        ]

        def client(**kwargs):
            return stack.enter_context(httpx.Client(base_url=origin, verify=tls, trust_env=False, **kwargs))

        visitor, owner, member, other = [client() for _ in range(4)]
        server_args = (backend_port, origin, forwarded_ips)
        with ledger_container(image, live_volume, *server_args, backups=backups) as live:
            wait_for_server(visitor)
            entry_id = exercise(owner, member, other, origin, http_origin)
            profiles = [session.get("/api/me").raise_for_status().json() for session in (owner, member, other)]
            members = owner.get("/api/members").raise_for_status().json()
            other_id = other.post("/api/entries", json=expense("other-household", 2100)).raise_for_status().json()["id"]
            read_item = add_shopping_item(owner, "rehearsal-milk", "우유")
            unread_item = add_shopping_item(owner, "rehearsal-apples", "사과")
            unread_notice = {
                "item_id": unread_item["id"], "name": "사과", "list_name": "주간 장보기", "author_name": "owner",
            }
            member.post(f"{NOTICES}/read", json={"item_ids": [read_item["id"]]}).raise_for_status()
            assert_shopping(owner, member, other, [read_item, unread_item], [unread_notice])
            output = docker("exec", live, "sh", "-c", 'exec python tools/backup.py daily "$LEDGER_DB" /backups')
            snapshot = PurePosixPath(output.partition(": ")[2])
            assert snapshot.parent == PurePosixPath(BACKUP_DIR) and snapshot.match("daily-*.sqlite3"), output
            backup_time = datetime.strptime(snapshot.stem, "daily-%Y%m%dT%H%M%S%fZ").replace(tzinfo=timezone.utc)
            permissions = docker("exec", live, "stat", "-c", "%u:%g:%a", BACKUP_DIR)
            assert permissions == "65532:65532:700", permissions
            later_id = owner.post("/api/entries", json=expense("after-backup", 4200)).raise_for_status().json()["id"]
            member.post(f"{ITEMS}/{read_item['id']}/purchase", json={}).raise_for_status()
            member.post(f"{NOTICES}/read", json={"item_ids": [unread_item["id"]]}).raise_for_status()

        docker(
            "run", "--rm",
            "--mount", f"type=volume,src={backups},dst={BACKUP_DIR},readonly",
            "--mount", f"type=volume,src={recovery_volume},dst={DATA_DIR}",
            image, "python", "tools/backup.py", "restore", str(snapshot), RESTORE_DB,
        )
        restore_time = datetime.now(timezone.utc)
        restored_owner, restored_member, restored_other = [
            client(cookies=session.cookies) for session in (owner, member, other)
        ]
        with ledger_container(image, recovery_volume, *server_args, database=RESTORE_DB):
            wait_for_server(visitor)
            recovered_sessions = (restored_owner, restored_member, restored_other)
            for session, label, profile in zip(recovered_sessions, ("owner", "member", "other"), profiles):
                stale = session.get("/api/me")
                assert "cookie" in stale.request.headers and stale.status_code == 401, stale
                login_as(session, label)
                assert session.get("/api/me").raise_for_status().json() == profile
            assert restored_owner.get("/api/members").raise_for_status().json() == members
            restored_shopping = assert_shopping(*recovered_sessions, [read_item, unread_item], [unread_notice])
            recovered = assert_ledger(restored_owner, {entry_id}, 13000)
            assert_ledger(restored_member, {entry_id}, 13000)
            other_recovered = assert_ledger(restored_other, {other_id}, 2100)
            assert restored_other.get(f"/api/entries/{entry_id}").status_code == 404
            assert restored_owner.get(f"/api/entries/{other_id}").status_code == 404
            recovered_id = restored_member.post(
                "/api/entries", json=expense("after-recovery", 3100),
            ).raise_for_status().json()["id"]
            recovered_after_write = assert_ledger(restored_owner, {entry_id, recovered_id}, 16100)

        with ledger_container(image, live_volume, *server_args):
            wait_for_server(visitor)
            assert owner.get("/api/me").raise_for_status().json() == profiles[0]
            original = assert_ledger(owner, {entry_id, later_id}, 17200)
            assert_ledger(member, {entry_id, later_id}, 17200)
            assert_ledger(other, {other_id}, 2100)
            original_shopping = assert_shopping(owner, member, other, [unread_item], [])
        return {
            "image": image, "backup_file": snapshot.name, "backup_time_utc": backup_time.isoformat(),
            "restore_time_utc": restore_time.isoformat(), "restored_household": recovered,
            "restored_other_household": other_recovered, "restored_after_write": recovered_after_write,
            "original_household": original, "original_sessions_preserved": True,
            "restored_sessions_invalidated": len(profiles), "restored_logins_verified": len(profiles),
            "membership_preserved": True, "household_isolation_verified": True,
            "restored_shopping": restored_shopping, "original_shopping": original_shopping,
            "shopping_household_isolation_verified": True,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", default="family-ledger:https-rehearsal")
    parser.add_argument("--caddy", default="caddy")
    parser.add_argument("--forwarded-allow-ips", help="Docker proxy address as received by Uvicorn")
    args = parser.parse_args()
    forwarded_ips = args.forwarded_allow_ips or docker(
        "network", "inspect", "bridge", "--format", "{{(index .IPAM.Config 0).Gateway}}",
    )
    http_port, https_port, backend_port = loopback_ports()
    origin = f"https://127.0.0.1:{https_port}"
    http_origin = f"http://127.0.0.1:{http_port}"
    with tempfile.TemporaryDirectory(prefix="family-ledger-https-") as directory:
        storage = Path(directory)
        env = os.environ | {
            "XDG_CONFIG_HOME": str(storage / "config"), "XDG_DATA_HOME": str(storage / "data"),
            "LEDGER_PROXY_HOST": "127.0.0.1", "LEDGER_PROXY_BIND": "127.0.0.1",
            "LEDGER_PROXY_HTTP_PORT": f":{http_port}", "LEDGER_PROXY_HTTPS_PORT": f":{https_port}",
            "LEDGER_PROXY_UPSTREAM": f"127.0.0.1:{backend_port}",
        }
        with (storage / "caddy.log").open("w+") as proxy_log:
            proxy = subprocess.Popen(
                [args.caddy, "run", "--config", str(CONFIG), "--adapter", "caddyfile"],
                env=env, stdout=proxy_log, stderr=proxy_log,
            )
            try:
                ca = storage / "data/caddy/pki/authorities/local/root.crt"
                tls = verified_tls(proxy, ca)
                result = rehearse_backup(args.image, backend_port, origin, http_origin, forwarded_ips, tls)
            except Exception:
                proxy_log.seek(0)
                print("\n".join(proxy_log.read().splitlines()[-20:]), flush=True)
                raise
            finally:
                proxy.terminate()
                proxy.wait(timeout=10)
    print("Daily restore: " + json.dumps(result, sort_keys=True))
    print(f"HTTPS, secure cookies, isolation, HTTP write rejection and recreated container verified ({forwarded_ips})")


if __name__ == "__main__":
    main()
