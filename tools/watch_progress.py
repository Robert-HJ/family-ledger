"""Compare hourly observations of this checkout without treating a quiet worker as dead."""

import fcntl
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import tempfile

if __package__:
    from .queue import inspect_queue
else:
    from queue import inspect_queue


def observe(state_dir, slot, head, report):
    task = report["next"] or {}
    checkpoint = {
        "head": head,
        "task": task.get("id"),
        "checkpoint": task.get("checkpoint"),
        "status": report["status"],
        "release_complete": report.get("release_complete", False),
    }
    path = state_dir / "family-ledger-observation.json"
    with (state_dir / "family-ledger-observation.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            previous = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            previous = {}
        if not isinstance(previous, dict):
            previous = {}
        if previous.get("slot") == slot and previous.get("checkpoint") == checkpoint:
            return previous

        unchanged = previous.get("checkpoint") == checkpoint
        action = report["status"]
        if checkpoint["release_complete"]:
            action = "report_release"
        elif task and unchanged:
            action = "inspect_owner_and_resume"
        result = {"slot": slot, "checkpoint": checkpoint, "action": action}
        # A stopped observation must leave the last complete one readable.
        f = tempfile.NamedTemporaryFile(mode="w", dir=state_dir, encoding="utf-8", delete=False)
        temp_path = Path(f.name)
        try:
            with f:
                json.dump(result, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp_path, path)
        finally:
            temp_path.unlink(missing_ok=True)
        return result


def main():
    root = Path(__file__).resolve().parents[1]

    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()

    report = inspect_queue(json.loads((root / "tasks.json").read_text(encoding="utf-8")))
    slot = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H")
    observation = observe(Path(git("rev-parse", "--absolute-git-dir")), slot, git("rev-parse", "HEAD"), report)
    blocked_ids = {task["id"] for task in report["blocked"]}
    recheck = []
    if "ios" in blocked_ids and shutil.which("xcodebuild"):
        recheck.append("ios")
    if "private_remote" in blocked_ids and git("remote"):
        recheck.append("private_remote")
    print(json.dumps({**observation, "runnable": report["runnable"], "blocked": report["blocked"],
                      "recheck": recheck}, ensure_ascii=False, indent=2))
    if observation["action"] == "inspect_owner_and_resume":
        print("이전 시간 점검과 저장 지점이 같습니다. 작업자와 파일 변경을 확인하고, 중단됐으면 이어가세요.",
              file=sys.stderr)


if __name__ == "__main__":
    main()
