"""실제 create_agent ReAct 루프와 미들웨어를 대본이 정해진 모델로 실행한다."""
import asyncio

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from app.llm import LLM


class ScriptedModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


@tool
def search_logs(service: str) -> str:
    """로그 검색"""
    return f"[LOG:{service}:0001] boom"


def call(n):
    return AIMessage("", tool_calls=[{"name": "search_logs", "args": {"service": "a"}, "id": f"c{n}"}])


def run(settings, monkeypatch, script):
    monkeypatch.setattr(LLM, "_model", lambda self, deep: ScriptedModel(messages=iter(script)))
    seen = []
    answer, outputs = asyncio.run(LLM(settings).investigate(
        "s", "u", [search_logs], lambda n, a: seen.append((n, a)), checkpointer=InMemorySaver(), thread_id="t"))
    return answer, outputs, seen


def test_tool_loop_collects_outputs(settings, monkeypatch):
    answer, outputs, seen = run(settings, monkeypatch, [call(1), AIMessage("결론")])
    assert answer == "결론" and outputs == ["[LOG:a:0001] boom"] and seen == [("search_logs", {"service": "a"})]


def test_runaway_loop_is_limited(settings, monkeypatch):
    answer, outputs, _ = run(settings, monkeypatch, [call(i) for i in range(16)] + [AIMessage("한도 내 결론")])
    assert answer == "한도 내 결론" and sum(o.startswith("[LOG") for o in outputs) == 14
