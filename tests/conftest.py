import os
import sys
import time
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["ANTHROPIC_API_KEY"] = "test-key-not-used"

from app.config import get_settings  # noqa: E402
from app.schemas import Action, Diagnosis, Hypothesis, Review, Triage  # noqa: E402


class HashEmbedder:
    """네트워크 없이 쓰는 결정적 임베딩."""

    def embed(self, texts):
        for text in texts:
            vector = np.full(64, 1e-6, dtype="float32")
            for char in text:
                vector[ord(char) % 64] += 1
            yield vector


class FakeLLM:
    """Claude만 대체한다. 조사 단계는 전달받은 실제 도구를 호출한다."""

    def __init__(self, action_type="rollback_deployment"):
        self.action_type = action_type
        self.bad_evidence_once = False
        self.fail_once = None
        self.diagnosis_prompts: list[str] = []
        self.seen_tools: set[str] = set()
        self.chat_prompts: list[str] = []

    async def structured(self, schema, system, user, *, deep=False):
        if schema is Triage:
            return Triage(symptoms=["5xx"], affected_services=["payment-api"], category="unknown", severity_reason="에러율 50% 이상",
                          severity="SEV1", search_queries=["커넥션 풀 고갈"])
        if schema is Review:
            return Review(checks=["근거 확인"], issues=[], verdict="approve")
        if self.fail_once:
            error, self.fail_once = self.fail_once, None
            raise error
        self.diagnosis_prompts.append(user)
        evidence = ["LOG:payment-api:9999"] if self.bad_evidence_once else ["CHANGE:CHG-3101"]
        self.bad_evidence_once = False
        action = dict(target="payment-api", detail="v2.13.4", rationale="누수 제거", risk="low", rollback_plan="재배포", evidence_ids=evidence)
        return Diagnosis(
            hypotheses=[Hypothesis(title="커넥션 누수", reasoning="배포 후 증가", counter_evidence="없음", evidence_ids=evidence, confidence="high")],
            root_cause="v2.14.0의 커넥션 누수", customer_impact="결제 실패", open_questions=[],
            actions=[Action(title="완화 조치", action_type=self.action_type, **action), Action(title="누수 경고 알림 등록", action_type="manual", **action)],
        )

    async def text(self, system, user):
        return "# 장애 보고서: 결제\n## 요약\n커넥션 누수로 결제가 실패했다.\n## 근본 원인\n환불 대사 배치의 누수"

    async def investigate(self, system, user, tools, on_tool, *, checkpointer=None, thread_id=""):
        by_name = {t.name: t for t in tools}
        self.seen_tools |= set(by_name)
        if thread_id:
            self.chat_prompts.append(user)
            return "롤백이 안전합니다.", []
        calls = [("search_logs", {"service": "payment-api"}), ("get_recent_changes", {"service": "payment-api"}),
                 ("search_knowledge", {"query": "커넥션 풀 고갈"})]
        outputs = []
        for name, args in calls:
            if name in by_name:
                on_tool(name, args)
                result = await by_name[name].ainvoke(args)
                outputs.append(result if isinstance(result, str) else "".join(b["text"] for b in result))
        return "조사 결과", outputs


@pytest.fixture
def fake_llm():
    return FakeLLM()


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("VAR_DIR", str(tmp_path))
    get_settings.cache_clear()
    yield get_settings()
    get_settings.cache_clear()


@pytest.fixture
def client(settings, fake_llm):
    from fastapi.testclient import TestClient

    from app.api import create_app

    with TestClient(create_app(llm=fake_llm, embedder=HashEmbedder())) as test_client:
        yield test_client


def wait_for(client, incident_id, *statuses, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = client.get(f"/api/incidents/{incident_id}").json()
        if data["status"] in statuses:
            return data
        time.sleep(0.05)
    raise AssertionError(f"{statuses} 상태가 되지 않음: {data['status']} {data['error']}")
