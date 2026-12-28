import json

import httpx
import pytest

from app.config import get_settings
from app.graph import collect_evidence
from app.rag import KnowledgeBase, chunk_document, tokenize
from app.security import mask
from tests.conftest import HashEmbedder


@pytest.mark.parametrize("secret", [
    "a.b+c@corp.co.kr", "010-1234-5678", "900101-1234567", "1234-5678-9012-3456", "password=abc123!", "Bearer abcdefghijkl",
    "sk-ant-REDACTED", "eyJhbGciOi.eyJzdWIiOi.c2lnbmF0dXJl",
])
def test_mask_hides_secret(secret):
    text, count = mask(f"앞 {secret} 뒤")
    assert secret not in text and count >= 1 and text.startswith("앞 ") and text.endswith(" 뒤")


def test_mask_keeps_diagnostic_values():
    line = "2026-12-19T14:11:02 ERROR 10.0.3.12:5432 timeout after 30000ms (total=50, active=50)"
    assert mask(line) == (line, 0)


def test_evidence_parsing():
    found = collect_evidence(["[LOG:a:0001] boom\n[METRIC:a:1] x\n(안내문)", "[DOC:RB-001#1] 제목\n본문1\n본문2\n---\n[DOC:RB-002#1] t\nb"])
    assert found == {"LOG:a:0001": "boom", "METRIC:a:1": "x", "DOC:RB-001#1": "제목\n본문1\n본문2", "DOC:RB-002#1": "t\nb"}


def test_tokenizer_tolerates_korean_particles():
    assert set(tokenize("인증서가")) & set(tokenize("인증서를")) == {"인증", "증서"}


def test_document_without_metadata_is_rejected():
    with pytest.raises(ValueError):
        chunk_document("# 제목만 있는 문서")


def test_search_filters_type_and_degrades_without_embeddings(tmp_path):
    class Broken:
        def embed(self, texts):
            raise RuntimeError("offline")

    sources = [get_settings().data_dir / "knowledge"]
    hybrid = KnowledgeBase(sources, tmp_path / "a", "m", HashEmbedder())
    assert hybrid.semantic and {c.type for c in hybrid.search("인증서 만료", "incident")} == {"incident"}
    keyword = KnowledgeBase(sources, tmp_path / "b", "m", Broken())
    assert not keyword.semantic and keyword.search("인증서 만료 갱신", "runbook")[0].doc_id == "RB-003"


async def _capture_request(settings, monkeypatch):
    """실제 LLM이 만드는 HTTP 요청을 가로채 Opus 5.6이 거부하는 값이 없는지 확인한다."""
    from app.llm import LLM
    from app.schemas import Diagnosis

    captured = []

    async def send(self, request, **kwargs):
        captured.append(request)
        body = {"type": "error", "error": {"type": "invalid_request_error", "message": "Your credit balance is too low"}}
        return httpx_module.Response(400, json=body, request=request)

    import anthropic._base_client as base
    httpx_module = getattr(base, "httpx2", None) or getattr(base, "httpx", httpx)
    monkeypatch.setattr(httpx_module.AsyncClient, "send", send)
    with pytest.raises(Exception) as error:
        await LLM(settings).structured(Diagnosis, "s", "u", deep=True)
    return captured, error.value


def test_claude_request_shape(settings, monkeypatch):
    import asyncio

    from app.llm import friendly_error

    captured, error = asyncio.run(_capture_request(settings, monkeypatch))
    payload = json.loads(captured[0].content)
    assert payload["model"] == "claude-opus-5-6" and payload["stream"] is True
    assert payload["thinking"]["type"] == "adaptive" and payload["output_config"]["effort"] == "medium"
    assert payload["output_config"]["format"]["type"] == "json_schema"
    assert not {"temperature", "top_p", "top_k", "tool_choice"} & payload.keys()
    assert payload["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in captured[0].headers["anthropic-beta"]
    assert "크레딧" in friendly_error(error)


def test_provider_selection(settings, monkeypatch):
    assert (settings.provider, settings.model) == ("anthropic", "claude-opus-5-6")
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    assert settings.provider == "anthropic"  # 두 키가 모두 있으면 Claude
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert (settings.provider, settings.model) == ("gemini", "gemini-4-hydrogen")


def test_gemini_structured_output_over_http(settings, monkeypatch):
    """로컬 HTTP 서버로 Gemini 요청 형식과 응답 해석을 확인한다."""
    import asyncio
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    import app.llm as llm

    llm_class = llm.RetryingGemini
    from app.schemas import Review

    requests, replies = [], [
        (200, {"candidates": [{"content": {"role": "model", "parts": [{"text": '{"checks": ["확인"], "issues": [], "verdict": "approve"}'}]}, "finishReason": "STOP"}]}),
        (400, {"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.", "status": "INVALID_ARGUMENT"}}),
        (200, {"candidates": [{"content": {"role": "model", "parts": []}, "finishReason": "SAFETY"}]}),
    ]

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append((self.path, json.loads(self.rfile.read(int(self.headers["content-length"])))))
            status, body = replies[len(requests) - 1]
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setattr(llm, "RetryingGemini", lambda **k: llm_class(base_url=f"http://127.0.0.1:{server.server_port}", **k))
    monkeypatch.setattr(settings, "llm_provider", "gemini")
    monkeypatch.setattr(settings, "gemini_rpm", 6000)

    async def scenario():
        client = llm.LLM(settings)
        assert (await client.structured(Review, "s", "u", deep=True)).verdict == "approve"
        with pytest.raises(Exception) as bad_key:
            await client.structured(Review, "s", "u")
        assert "인증" in llm.friendly_error(bad_key.value)
        with pytest.raises(llm.AgentError, match="거절"):
            await client.structured(Review, "s", "u")

    asyncio.run(scenario())
    server.shutdown()
    path, body = requests[0]
    config = body["generationConfig"]
    assert "gemini-4-hydrogen:generateContent" in path and config["responseMimeType"] == "application/json"
    assert "medium" in str(config["thinkingConfig"]).lower() and "temperature" not in config


def test_stalled_gemini_request_times_out(settings, monkeypatch):
    """응답하지 않는 서버를 무한정 기다리지 않아야 한다."""
    import asyncio
    import socket
    import time

    import app.llm as llm

    llm_class = llm.RetryingGemini

    silent = socket.create_server(("127.0.0.1", 0))
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setattr(llm, "RetryingGemini", lambda **k: llm_class(
        base_url=f"http://127.0.0.1:{silent.getsockname()[1]}", **k))
    monkeypatch.setattr(settings, "llm_provider", "gemini")
    monkeypatch.setattr(settings, "gemini_rpm", 6000)
    monkeypatch.setattr(settings, "llm_timeout", 1)
    monkeypatch.setattr(llm_class, "_paused", {})
    messages = []
    monkeypatch.setattr(llm.log, "warning", lambda *a: messages.append(a))
    started = time.time()
    with pytest.raises(Exception) as error:
        asyncio.run(llm.LLM(settings).text("s", "u"))
    silent.close()
    assert time.time() - started < 15 and len(messages) == 4 and "연결할 수 없습니다" in llm.friendly_error(error.value)


def test_dropped_connection_is_retried(settings, monkeypatch):
    import asyncio

    import aiohttp
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from langchain_google_genai import ChatGoogleGenerativeAI

    import app.llm as llm

    failures = [OSError(121, "연결 끊김"), aiohttp.ServerDisconnectedError()]

    async def flaky(self, *args, **kwargs):
        if failures:
            raise failures.pop(0)
        return ChatResult(generations=[ChatGeneration(message=AIMessage("복구"))])

    async def no_wait(seconds):
        pass

    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setattr(ChatGoogleGenerativeAI, "_agenerate", flaky)
    monkeypatch.setattr(llm.asyncio, "sleep", no_wait)
    monkeypatch.setattr(settings, "llm_provider", "gemini")
    assert asyncio.run(llm.LLM(settings).text("s", "u")) == "복구"


def test_daily_quota_switches_model(settings, monkeypatch):
    import asyncio

    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from langchain_google_genai import ChatGoogleGenerativeAI
    from langchain_google_genai.chat_models import GoogleRateLimitError

    import app.llm as llm

    used = []

    async def limited(self, *args, **kwargs):
        used.append(self.model)
        if self.model == "gemini-4-hydrogen":
            raise GoogleRateLimitError("429 'quotaId': 'GenerateRequestsPerDayPerProjectPerModel-FreeTier' 'retryDelay': '1520s'")
        return ChatResult(generations=[ChatGeneration(message=AIMessage("전환"))])

    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setattr(ChatGoogleGenerativeAI, "_agenerate", limited)
    monkeypatch.setattr(llm.RetryingGemini, "_paused", {})
    monkeypatch.setattr(settings, "llm_provider", "gemini")
    monkeypatch.setattr(settings, "gemini_rpm", 6000)
    client = llm.LLM(settings)
    assert asyncio.run(client.text("s", "u")) == asyncio.run(client.text("s", "u")) == "전환"
    assert used == ["gemini-4-hydrogen", "gemini-3.6-flash", "gemini-3.6-flash"]  # 두 번째부터는 바로 다음 모델
    assert client._model(deep=False).model == "gemini-3.5-flash-lite"


def test_slow_or_failing_server_switches_model(settings, monkeypatch):
    """실제 HTTP로 504, 무응답, 분당 한도를 흉내 내고 다음 모델로 넘어가는지 확인한다."""
    import asyncio
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import app.llm as llm

    calls, behavior, llm_class = [], {}, llm.RetryingGemini
    ok = {"candidates": [{"content": {"role": "model", "parts": [{"text": "응답"}]}, "finishReason": "STOP"}]}
    replies = {
        "ok": (200, ok),
        "504": (504, {"error": {"code": 504, "message": "Deadline expired", "status": "DEADLINE_EXCEEDED"}}),
        "503": (503, {"error": {"code": 503, "message": "overloaded", "status": "UNAVAILABLE"}}),
        "minute": (429, {"error": {"code": 429, "message": "quota", "status": "RESOURCE_EXHAUSTED", "details": [
            {"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"}, {"retryDelay": "7s"}]}}),
    }

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["content-length"]))
            model = self.path.split("models/")[1].split(":")[0]
            calls.append(model)
            kind = behavior.get(model, "ok")
            if kind == "stall":
                time.sleep(3)
                return
            status, body = replies[kind]
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    waits = []

    async def no_wait(seconds):
        waits.append(seconds)
        llm_class._paused.clear()
        behavior.clear()

    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setattr(llm, "RetryingGemini", lambda **k: llm_class(base_url=f"http://127.0.0.1:{server.server_port}", **k))
    monkeypatch.setattr(settings, "llm_provider", "gemini")
    monkeypatch.setattr(settings, "gemini_rpm", 60000)
    monkeypatch.setattr(settings, "llm_timeout", 1)
    monkeypatch.setattr(settings, "gemini_fallback_models", "second,third")
    main = "gemini-4-hydrogen"

    def ask(**kinds):
        calls.clear()
        behavior.clear()
        behavior.update({main if k == "main" else k: v for k, v in kinds.items()})
        assert asyncio.run(llm.LLM(settings).text("s", "u")) == "응답"
        return list(calls)

    monkeypatch.setattr(llm_class, "_paused", {})
    assert ask(main="504") == [main, "second"]  # 같은 모델을 반복하지 않고 바로 전환
    assert ask() == ["second"]  # 쉬는 동안에는 느린 모델을 건너뛴다
    llm_class._paused.clear()
    assert ask(main="stall", second="503") == [main, "second", "third"]
    llm_class._paused.clear()
    assert ask(main="minute") == [main, "second"] and llm_class._paused[main] - time.time() < 9
    llm_class._paused.clear()
    monkeypatch.setattr(llm, "asyncio", type("A", (), {"sleep": staticmethod(no_wait)}))
    assert ask(main="minute", second="minute", third="minute") == [main, "second", "third", main]  # 잠시 기다린 뒤 한 번 더
    assert len(waits) == 1 and waits[0] <= 8
    server.shutdown()
