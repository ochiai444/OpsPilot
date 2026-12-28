from app.llm import AgentError
from tests.conftest import wait_for

INCIDENT = {"title": "결제 승인 5xx", "description": "문의: hong@example.com 결제가 실패합니다", "logs": "ERROR pool exhausted password=hunter2"}


def start(client, **override):
    return client.post("/api/incidents", json=INCIDENT | override).json()["id"]


def approve(client, incident, ids=None):
    ids = ids or [a["id"] for a in incident["diagnosis"]["actions"]]
    return client.post(f"/api/incidents/{incident['id']}/decision", json={"decision": "approve", "action_ids": ids, "approver": "당직자"})


def test_full_flow_approve_recover_publish(client, fake_llm):
    data = wait_for(client, start(client), "awaiting_approval")
    assert data["severity"] == "SEV1" and not data["executions"]
    assert "hong@example.com" not in str(data) and "hunter2" not in str(data) and data["masked_count"] == 2
    assert "CHANGE:CHG-3101" in data["evidence"] and "USERLOG:0001" in data["evidence"]
    assert any(k.startswith("DOC:RB-001") for k in data["evidence"])
    # LLM에게 실행 권한 도구가 전달되지 않아야 한다
    assert not fake_llm.seen_tools & {"execute_action", "check_recovery"} and "search_logs" in fake_llm.seen_tools

    assert client.post(f"/api/incidents/{data['id']}/publish").status_code == 409
    assert approve(client, data).status_code == 202
    done = wait_for(client, data["id"], "completed")
    assert [e["ok"] for e in done["executions"]] == [True, None]
    assert done["recovery"][0]["recovered"] is True
    assert "부록: 인용 근거 원문" in done["report"] and "v2.13.4 → v2.14.0" in done["report"]

    before = client.get("/health").json()["documents"]
    assert client.post(f"/api/incidents/{data['id']}/publish").status_code == 200
    assert client.get("/health").json()["documents"] == before + 1
    found = client.get("/api/knowledge", params={"query": "환불 대사 배치의 누수"}).json()["results"]
    assert data["id"] in {c["doc_id"] for c in found}


def test_fabricated_evidence_forces_revision(client, fake_llm):
    fake_llm.bad_evidence_once = True
    data = wait_for(client, start(client), "awaiting_approval")
    assert len(fake_llm.diagnosis_prompts) == 2 and "LOG:payment-api:9999" in fake_llm.diagnosis_prompts[1]
    assert data["invalid_evidence"] == []


def test_ineffective_action_triggers_rediagnosis_then_stops(client, fake_llm):
    fake_llm.action_type = "restart_service"
    data = wait_for(client, start(client), "awaiting_approval")
    approve(client, data, ["R1-A1"])
    second = wait_for(client, data["id"], "awaiting_approval")
    assert second["diagnosis"]["actions"][0]["id"] == "R2-A1"
    assert "회복되지 않았다" in fake_llm.diagnosis_prompts[-1]
    approve(client, second, ["R2-A1"])
    done = wait_for(client, data["id"], "completed")
    assert len(done["executions"]) == 2 and done["recovery"][0]["recovered"] is False


def test_reject_executes_nothing(client):
    data = wait_for(client, start(client), "awaiting_approval")
    client.post(f"/api/incidents/{data['id']}/decision", json={"decision": "reject", "approver": "당직자"})
    done = wait_for(client, data["id"], "completed")
    assert not done["executions"] and done["report"]


def test_rediagnose_uses_comment(client, fake_llm):
    data = wait_for(client, start(client), "awaiting_approval")
    url = f"/api/incidents/{data['id']}/decision"
    assert client.post(url, json={"decision": "rediagnose", "approver": "당직자"}).status_code == 409
    client.post(url, json={"decision": "rediagnose", "approver": "당직자", "comment": "DB 점검 이력도 고려"})
    wait_for(client, data["id"], "awaiting_approval")
    assert "DB 점검 이력도 고려" in fake_llm.diagnosis_prompts[-1]


def test_invalid_decisions(client):
    data = wait_for(client, start(client), "awaiting_approval")
    url = f"/api/incidents/{data['id']}/decision"
    assert client.post(url, json={"decision": "approve", "approver": "당직자", "action_ids": ["R9-A9"]}).status_code == 409
    assert client.get(f"/api/incidents/{data['id']}").json()["status"] == "awaiting_approval"
    assert client.post(url, json={"decision": "approve", "approver": "", "action_ids": ["R1-A1"]}).status_code == 422
    assert client.get("/api/incidents/none").status_code == 404


def test_failure_then_retry_resumes_from_checkpoint(client, fake_llm):
    fake_llm.fail_once = AgentError("일시 오류")
    failed = wait_for(client, start(client), "failed")
    assert failed["error"] == "일시 오류" and failed["log_report"]
    client.post(f"/api/incidents/{failed['id']}/retry")
    data = wait_for(client, failed["id"], "awaiting_approval")
    assert sum(e["agent"] == "분류" and e["kind"] == "result" for e in data["events"]) == 1


def test_chat_sends_context_only_when_changed(client, fake_llm):
    data = wait_for(client, start(client), "awaiting_approval")
    for question in ("왜 롤백인가요?", "위험은요?"):
        assert client.post(f"/api/incidents/{data['id']}/chat", json={"message": question}).status_code == 200
    assert "<incident_context>" in fake_llm.chat_prompts[0] and fake_llm.chat_prompts[1] == "위험은요?"
    assert len(client.get(f"/api/incidents/{data['id']}").json()["chats"]) == 4


def test_pending_approval_survives_restart(settings, fake_llm):
    from fastapi.testclient import TestClient

    from app.api import create_app
    from tests.conftest import HashEmbedder

    with TestClient(create_app(llm=fake_llm, embedder=HashEmbedder())) as first:
        data = wait_for(first, start(first), "awaiting_approval")
    with TestClient(create_app(llm=fake_llm, embedder=HashEmbedder())) as second:
        assert approve(second, data).status_code == 202
        assert wait_for(second, data["id"], "completed")["recovery"][0]["recovered"] is True


def test_service_board_shows_virtual_services_without_answers(client):
    services = client.get("/api/services").json()
    assert {"payment-api", "auth-gateway"} <= {s["name"] for s in services} and all(len(s["error_rates"]) > 1 for s in services)
    assert set(services[0]) == {"name", "description", "error_rates"}  # 시뮬레이터 정답은 노출하지 않는다
