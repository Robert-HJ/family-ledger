"""Rehearse the Dockerfile and host Caddy over loopback with a temporary CA and ledger."""

import argparse
import os
import socket
import ssl
import subprocess
import tempfile
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from uuid import uuid4

import httpx


ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "ops/proxy/Caddyfile"
MONTH = "2026-11"
PASSWORD = "synthetic rehearsal password"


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
def ledger_container(image, volume, port, origin, forwarded_ips):
    name = f"{volume}-{uuid4().hex[:8]}"
    docker(
        "run", "-d", "--name", name,
        "-p", f"127.0.0.1:{port}:8000",
        "--mount", f"type=volume,src={volume},dst=/var/lib/family-ledger",
        "-e", f"LEDGER_PUBLIC_ORIGIN={origin}", "-e", f"FORWARDED_ALLOW_IPS={forwarded_ips}",
        image,
    )
    try:
        yield
    except Exception:
        print(docker("logs", "--tail", "20", name), flush=True)
        raise
    finally:
        docker("stop", "--time", "5", name)
        docker("rm", name)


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


def exercise(owner, member, other, origin, http_origin):
    def register(client, label, **extra):
        response = client.post("/api/auth/register", json={
            "email": f"{label}@example.test", "name": label, "password": PASSWORD, **extra,
        })
        assert response.status_code == 201, response.text

    register(owner, "owner")
    owner.post("/api/auth/logout", json={}).raise_for_status()
    login = owner.post("/api/auth/login", json={"email": "owner@example.test", "password": PASSWORD})
    login.raise_for_status()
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
    fields = {
        "client_id": "https-rehearsal", "kind": "expense", "transaction_date": f"{MONTH}-30",
        "account": "현금", "category": "식비", "amount_krw": 13000,
    }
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
    volume = docker("volume", "create", f"family-ledger-https-{uuid4().hex[:12]}")
    try:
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
                    with ExitStack() as stack:
                        owner, member, other = [
                            stack.enter_context(httpx.Client(base_url=origin, verify=tls, trust_env=False))
                            for _ in range(3)
                        ]
                        with ledger_container(args.image, volume, backend_port, origin, forwarded_ips):
                            wait_for_server(owner)
                            entry_id = exercise(owner, member, other, origin, http_origin)
                        with ledger_container(args.image, volume, backend_port, origin, forwarded_ips):
                            visitor = stack.enter_context(httpx.Client(base_url=origin, verify=tls, trust_env=False))
                            wait_for_server(visitor)
                            assert owner.get("/api/me").status_code == 200
                            assert owner.get(f"/api/summary?month={MONTH}").json()["net_expense_krw"] == 13000
                            assert member.get(f"/api/entries?month={MONTH}").json()[0]["id"] == entry_id
                            assert other.get(f"/api/entries?month={MONTH}").json() == []
                except Exception:
                    proxy_log.seek(0)
                    print("\n".join(proxy_log.read().splitlines()[-20:]), flush=True)
                    raise
                finally:
                    proxy.terminate()
                    proxy.wait(timeout=10)
    finally:
        docker("volume", "rm", volume)
    print(f"HTTPS, secure cookies, isolation, HTTP write rejection and recreated container verified ({forwarded_ips})")


if __name__ == "__main__":
    main()
