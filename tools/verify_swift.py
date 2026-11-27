"""Run the Swift package tests against a disposable local ledger API."""

import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parents[1]


def swift_executable():
    if configured := os.environ.get("SWIFT"):
        executable = shutil.which(configured)
        return str(Path(executable).absolute()) if executable else None
    if compiler := shutil.which(os.environ.get("SWIFTC") or "swiftc"):
        sibling = Path(compiler).absolute().with_name("swift")
        if shutil.which(sibling):
            return str(sibling)
    executable = shutil.which("swift")
    return str(Path(executable).absolute()) if executable else None


def wait_for_server(server, origin):
    opener = build_opener(ProxyHandler({}))
    for _ in range(100):
        if server.poll() is not None:
            raise RuntimeError("The disposable ledger API stopped during startup.")
        try:
            with opener.open(origin, timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("The disposable ledger API did not become ready.")


def verify(swift):
    with tempfile.TemporaryDirectory(prefix="ledger-swift-") as temp, socket.socket() as listener:
        work = Path(temp)
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        fd = listener.fileno()
        with subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "ledger.server:app", "--fd", str(fd), "--log-level", "warning"],
            cwd=ROOT, pass_fds=(fd,), env={
                **os.environ, "LEDGER_DB": str(work / "ledger.sqlite3"),
                "LEDGER_INSECURE_DEV": "1", "LEDGER_PUBLIC_ORIGIN": origin,
            },
        ) as server:
            try:
                wait_for_server(server, origin)
                result = subprocess.run([
                    swift, "test", "--package-path", "ios", "--scratch-path", str(work / "build"),
                    "--cache-path", str(work / "cache"), "--config-path", str(work / "config"),
                    "--security-path", str(work / "security"),
                ], cwd=ROOT, env={
                    **os.environ, "LEDGER_IOS_TEST_ORIGIN": origin,
                    "XDG_CACHE_HOME": str(work / "xdg"), "CLANG_MODULE_CACHE_PATH": str(work / "modules"),
                })
                return result.returncode if result.returncode >= 0 else 128 - result.returncode
            finally:
                server.terminate()
                try:
                    server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server.kill()


def stop(signum, _frame):
    raise SystemExit(128 + signum)


def main():
    swift = swift_executable()
    if swift is None:
        print("Swift executable not found. Set SWIFT, use a SWIFTC toolchain with a sibling swift, or update PATH.",
              file=sys.stderr)
        return 127
    signal.signal(signal.SIGTERM, stop)
    return verify(swift)


if __name__ == "__main__":
    sys.exit(main())
