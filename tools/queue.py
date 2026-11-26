"""Validate the committed work queue and print the next resumable task."""

import json
from graphlib import TopologicalSorter
from pathlib import Path


def next_step(steps):
    graph = {s["id"]: s.get("needs", []) for s in steps}
    if not graph or len(graph) != len(steps):
        raise ValueError("작업을 하나 이상 등록하고 고유한 ID를 지정하세요.")
    for key, needs in graph.items():
        if set(needs).difference(graph):
            raise ValueError(f"{key}: 선행 작업 ID를 확인하세요.")
    tuple(TopologicalSorter(graph).static_order())

    done = {s["id"] for s in steps if s["state"] == "done"}
    options = {"ready": [], "active": []}
    for step in steps:
        key, state = step["id"], step["state"]
        unmet = set(graph[key]).difference(done)
        if state == "blocked":
            if not step.get("reason", "").strip():
                raise ValueError(f"{key}: 재개 조건이 필요합니다.")
        elif state == "done":
            if unmet or not step.get("evidence", "").strip():
                raise ValueError(f"{key}: 선행 작업과 검증 근거를 확인하세요.")
        elif state in options:
            if state == "active" and unmet:
                raise ValueError(f"{key}: 선행 작업이 아직 진행 중입니다.")
            if not unmet:
                options[state].append(key)
        else:
            raise ValueError(f"{key}: 알 수 없는 상태 {state}")
    candidates = options["active"] or options["ready"]
    return candidates[0] if candidates else None


if __name__ == "__main__":
    data = Path(__file__).resolve().parents[1] / "tasks.json"
    tasks = json.loads(data.read_text(encoding="utf-8"))
    selected = next_step(tasks)
    if selected:
        task = next(t for t in tasks if t["id"] == selected)
        print(f"다음 작업 [{selected}] {task['title']}")
        print(task["acceptance"])
    elif all(t["state"] == "done" for t in tasks):
        print("등록된 작업을 모두 완료했습니다.")
    else:
        print("진행 가능한 작업이 없습니다.")
    for task in tasks:
        if task["state"] == "blocked":
            print(f"대기 [{task['id']}] {task['reason']}")
