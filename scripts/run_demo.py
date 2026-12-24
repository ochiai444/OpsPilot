"""예시 장애 3건을 실제 LLM으로 처리하고 결과를 docs/실행결과.md에 저장한다.

서버(python run.py)를 켠 상태에서 실행한다: python scripts/run_demo.py [API 주소]
시뮬레이션 환경이므로 자동 실행 가능한 조치를 '데모 승인자' 이름으로 승인한다.
"""
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
API = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8000"
EXPECTED = ["rollback_deployment", "disable_feature_flag", "renew_certificate"]
QUESTION = "이 조치 대신 서비스를 재시작하면 안 되나요?"


def wait(client: httpx.Client, incident_id: str) -> dict:
    deadline = time.time() + 1200
    while time.time() < deadline:
        data = client.get(f"/api/incidents/{incident_id}").raise_for_status().json()
        if data["status"] == "failed":
            sys.exit(f"{data['title']} 실패: {data['error']}")
        if data["status"] != "running":
            return data
        time.sleep(3)
    sys.exit("20분 안에 끝나지 않아 중단했습니다.")


def main() -> None:
    client = httpx.Client(base_url=API, timeout=300)
    health = client.get("/health").raise_for_status().json()
    lines = ["# 실행 결과", "", f"- 모델: `{health['model']}`", f"- 검색 방식: {health['search_mode']}", ""]
    for number, (sample, expected) in enumerate(zip(client.get("/api/samples").json(), EXPECTED), 1):
        # 중간에 멈춘 뒤 다시 실행하면 이미 끝난 사례는 그대로 쓴다.
        done = [i["id"] for i in client.get("/api/incidents").json() if i["title"] == sample["title"] and i["status"] == "completed"]
        incident_id = done[0] if done else client.post("/api/incidents", json=sample).raise_for_status().json()["id"]
        print(f"[{number}/3] {sample['title']} ({incident_id})", flush=True)
        data = wait(client, incident_id)
        first = data
        while data["status"] == "awaiting_approval":
            ids = [a["id"] for a in data["diagnosis"]["actions"] if a["action_type"] != "manual"]
            body = {"decision": "approve" if ids else "reject", "action_ids": ids, "approver": "데모 승인자"}
            client.post(f"/api/incidents/{incident_id}/decision", json=body).raise_for_status()
            data = wait(client, incident_id)
        if not data["chats"]:
            client.post(f"/api/incidents/{incident_id}/chat", json={"message": QUESTION}).raise_for_status()
            data = client.get(f"/api/incidents/{incident_id}").json()
        answer = data["chats"][1]["text"]
        decided = next(e["at"] for e in data["events"] if e["agent"] == "승인")
        reviewed = [e["at"] for e in data["events"] if e["agent"] == "검토" and e["at"] <= decided][-1]
        seconds = (datetime.fromisoformat(reviewed) - datetime.fromisoformat(data["created_at"])).total_seconds()
        correct = expected in {a["action_type"] for a in first["diagnosis"]["actions"]}
        recovered = bool(data["recovery"]) and all(r["recovered"] for r in data["recovery"])
        print(f"      기대한 조치 제안: {correct}, 회복: {recovered}", flush=True)
        lines += [
            f"## {number}. {data['title']}", "", f"**입력** {sample['description']}", "",
            f"- 등급: {first['severity']}", f"- 근본 원인: {first['diagnosis']['root_cause']}",
            f"- 제안한 조치: {', '.join(a['title'] for a in first['diagnosis']['actions'])}",
            f"- 기대한 조치 포함: {'예' if correct else '아니요'}", f"- 조치 후 회복: {'예' if recovered else '아니요'}",
            f"- 진단까지 걸린 시간: {seconds:.0f}초", "", "### 진행 기록", "",
            *[f"- {e['at'][11:]} **{e['agent']}** {e['text']}" for e in data["events"]], "",
            f"### 후속 질문: {QUESTION}", "", answer, "", "### 생성된 보고서", "",
            *["##" + line if line.startswith("#") else line for line in data["report"].splitlines()], "",
        ]
        (ROOT / "docs" / "실행결과.md").write_text("\n".join(lines), encoding="utf-8")
    print("저장했습니다: docs/실행결과.md")


if __name__ == "__main__":
    main()
