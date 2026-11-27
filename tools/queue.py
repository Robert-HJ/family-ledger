"""Validate the committed work queue and report what can resume."""

import argparse
import json
from graphlib import TopologicalSorter
from pathlib import Path


def inspect_queue(steps):
    graph = {s["id"]: s.get("needs", []) for s in steps}
    if not graph or len(graph) != len(steps):
        raise ValueError("작업을 하나 이상 등록하고 고유한 ID를 지정하세요.")
    for key, needs in graph.items():
        if set(needs).difference(graph):
            raise ValueError(f"{key}: 선행 작업 ID를 확인하세요.")
    tuple(TopologicalSorter(graph).static_order())

    done = {s["id"] for s in steps if s["state"] == "done"}
    options = {"ready": [], "active": []}
    blocked = []
    waiting = []
    for step in steps:
        key, state = step["id"], step["state"]
        unmet = [dependency for dependency in graph[key] if dependency not in done]
        if state == "blocked":
            reason = step.get("reason", "").strip()
            if not reason:
                raise ValueError(f"{key}: 재개 조건이 필요합니다.")
            blocked.append({"id": key, "reason": reason})
        elif state == "done":
            if unmet or not step.get("evidence", "").strip():
                raise ValueError(f"{key}: 선행 작업과 검증 근거를 확인하세요.")
        elif state in options:
            if state == "active" and unmet:
                raise ValueError(f"{key}: 선행 작업이 아직 진행 중입니다.")
            if not unmet:
                options[state].append(step)
        else:
            raise ValueError(f"{key}: 알 수 없는 상태 {state}")
        if unmet:
            waiting.append({"id": key, "unmet": unmet})

    candidates = options["active"] + options["ready"]
    if options["active"]:
        status = "resume"
    elif options["ready"]:
        status = "ready"
    elif len(done) == len(steps):
        status = "complete"
    else:
        status = "reconcile"
    return {
        "status": status,
        "release_complete": "release" in done,
        "next": candidates[0] if candidates else None,
        "runnable": [step["id"] for step in candidates],
        "blocked": blocked,
        "waiting": waiting,
    }


def next_step(steps):
    task = inspect_queue(steps)["next"]
    return task["id"] if task else None


def print_report(report):
    task = report["next"]
    if task:
        print(f"다음 작업 [{task['id']}] {task['title']}")
        print(task["acceptance"])
        if task["state"] == "active" and task.get("checkpoint"):
            print(f"재개 지점 [{task['id']}] {task['checkpoint']}")
    elif report["release_complete"] and report["status"] != "complete":
        print("정식판 인계가 검증됐습니다. 별도로 남은 작업은 아래에서 확인하세요.")
    elif report["status"] == "complete":
        print("등록된 작업을 모두 완료했습니다.")
    else:
        print("미완료 작업이 남아 있으며 등록된 작업 중 즉시 실행할 항목이 없습니다.")
        print("DECISIONS.md의 정식판 요구를 웹과 iOS 각각의 구현·검증 근거와 대조하세요.")
        print("현재 환경에서 해결할 수 있는 누락을 tasks.json에 등록하고 이어가세요.")
        print("외부 조건에 달린 항목만 남으면 각 차단 사유와 재개 지점을 기록하세요.")
        for entry in report["waiting"]:
            print(f"선행 작업 대기 [{entry['id']}] {', '.join(entry['unmet'])}")
    for entry in report["blocked"]:
        print(f"대기 [{entry['id']}] {entry['reason']}")


def main():
    parser = argparse.ArgumentParser(description="작업 상태와 재개할 항목을 확인합니다.")
    parser.add_argument("--json", action="store_true", help="작업 상태를 JSON으로 출력합니다.")
    args = parser.parse_args()
    data = Path(__file__).resolve().parents[1] / "tasks.json"
    tasks = json.loads(data.read_text(encoding="utf-8"))
    report = inspect_queue(tasks)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print_report(report)


if __name__ == "__main__":
    main()
