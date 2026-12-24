"""그래프 실행, 승인, 대화, 지식 등록을 관리하는 애플리케이션 서비스."""
import asyncio
import hashlib
import logging
import re
import uuid
from datetime import datetime

from langchain_core.tools import tool
from langgraph.types import Command

from app import prompts
from app.config import Settings
from app.graph import build_graph, describe_call, dump
from app.llm import AgentError, friendly_error
from app.ops_mcp import PRIVILEGED_TOOLS
from app.rag import KnowledgeBase, format_chunks
from app.schemas import DecisionIn, IncidentIn
from app.security import mask
from app.store import Store

log = logging.getLogger(__name__)


class Conflict(Exception):
    """현재 상태에서 허용되지 않는 요청."""


class IncidentService:
    def __init__(self, settings: Settings, llm, kb: KnowledgeBase, store: Store, ops_tools: dict, checkpointer):
        self.settings, self.llm, self.kb, self.store, self.checkpointer = settings, llm, kb, store, checkpointer
        self.ops_tools = ops_tools
        self._tasks: dict[str, asyncio.Task] = {}
        self._chatting: set[str] = set()

        @tool
        def search_knowledge(query: str, doc_type: str = "") -> str:
            """런북, 과거 장애, 운영 정책을 검색한다. doc_type은 runbook, incident, policy 중 하나이며 비우면 전체를 검색한다."""
            return format_chunks(kb.search(query, doc_type if doc_type in ("runbook", "incident", "policy") else ""))

        self.kb_tools = [search_knowledge]
        self.read_tools = [t for n, t in ops_tools.items() if n not in PRIVILEGED_TOOLS]
        policy = (settings.data_dir / "knowledge" / "POL-001.md").read_text(encoding="utf-8")
        self.graph = build_graph(llm, self.kb_tools, ops_tools, policy, settings, checkpointer)
        store.recover_interrupted()

    @staticmethod
    def _config(incident_id: str) -> dict:
        return {"configurable": {"thread_id": incident_id}, "recursion_limit": 60}

    def _start(self, incident_id: str, graph_input) -> None:
        self.store.update(incident_id, status="running", error="")
        self._tasks[incident_id] = asyncio.create_task(self._run(incident_id, graph_input))

    async def _run(self, incident_id: str, graph_input) -> None:
        try:
            async for mode, chunk in self.graph.astream(graph_input, self._config(incident_id), stream_mode=["custom", "updates"]):
                if mode == "custom":
                    self.store.add_event(incident_id, chunk["agent"], chunk["kind"], chunk["text"])
                elif "triage" in chunk:
                    self.store.update(incident_id, severity=chunk["triage"]["triage"]["severity"])
            state = await self.graph.aget_state(self._config(incident_id))
            self.store.update(incident_id, status="awaiting_approval" if state.next else "completed")
        except Exception as exc:
            log.exception("장애 %s 처리 실패", incident_id)
            message = friendly_error(exc)
            self.store.add_event(incident_id, "시스템", "error", message)
            self.store.update(incident_id, status="failed", error=message)
        finally:
            self._tasks.pop(incident_id, None)

    async def create(self, data: IncidentIn) -> str:
        incident_id = f"INC-{datetime.now():%Y%m%d}-{uuid.uuid4().hex[:6].upper()}"
        self.store.create(incident_id, mask(data.title)[0])
        self._start(incident_id, {"incident_id": incident_id, **data.model_dump()})
        return incident_id

    async def retry(self, incident_id: str) -> None:
        if self.store.get(incident_id)["status"] != "failed":
            raise Conflict("실패한 작업만 다시 시도할 수 있습니다.")
        self._start(incident_id, None)  # 마지막 체크포인트에서 이어서 실행

    async def decide(self, incident_id: str, data: DecisionIn) -> None:
        if self.store.get(incident_id)["status"] != "awaiting_approval":
            raise Conflict("승인을 기다리는 상태가 아닙니다.")
        # 아래 await 동안 같은 요청이 중복 처리되지 않도록 상태를 먼저 바꾼다.
        self.store.update(incident_id, status="running")
        try:
            values = (await self.graph.aget_state(self._config(incident_id))).values
            known = {a["id"] for a in values["diagnosis"]["actions"]}
            if data.decision == "approve" and (not data.action_ids or not set(data.action_ids) <= known):
                raise Conflict("승인할 조치를 다시 선택해 주세요.")
            if data.decision == "rediagnose" and not data.comment.strip():
                raise Conflict("재진단에 반영할 의견을 입력해 주세요.")
        except BaseException:
            self.store.update(incident_id, status="awaiting_approval")
            raise
        self._start(incident_id, Command(resume=data.model_dump() | {"comment": mask(data.comment)[0]}))

    async def detail(self, incident_id: str) -> dict:
        values = (await self.graph.aget_state(self._config(incident_id))).values
        keys = ("description", "masked_count", "triage", "log_report", "knowledge_report", "diagnosis", "invalid_evidence",
                "review", "executions", "recovery", "decision", "report", "evidence")
        return self.store.get(incident_id) | {k: values.get(k) for k in keys} | {
            "events": self.store.events(incident_id), "chats": self.store.chats(incident_id),
        }

    async def chat(self, incident_id: str, message: str) -> str:
        incident = self.store.get(incident_id)
        if incident["status"] not in ("awaiting_approval", "completed"):
            raise Conflict("진단이 끝난 뒤에 질문할 수 있습니다.")
        if incident_id in self._chatting:
            raise Conflict("이전 질문에 답변하고 있습니다.")
        self._chatting.add(incident_id)
        try:
            values = (await self.graph.aget_state(self._config(incident_id))).values
            context = dump({k: values.get(k) for k in ("title", "description", "triage", "diagnosis", "review", "executions", "recovery", "log_report", "knowledge_report")})
            digest = hashlib.sha256(context.encode()).hexdigest()
            question = mask(message)[0]
            # 시스템 프롬프트는 대화 내내 고정하고, 상황이 바뀐 때만 새 맥락을 메시지로 덧붙인다.
            changed = digest != incident["context_hash"]
            user = f"<incident_context>\n{context}\n</incident_context>\n{question}" if changed else question
            calls: list[str] = []
            answer, _ = await self.llm.investigate(
                prompts.CHAT, user, self.read_tools + self.kb_tools, lambda n, a: calls.append(describe_call(n, a)),
                checkpointer=self.checkpointer, thread_id=f"chat-{incident_id}",
            )
            self.store.update(incident_id, context_hash=digest)
            self.store.add_chat(incident_id, "user", question)
            self.store.add_chat(incident_id, "assistant", answer, calls)
            return answer
        except Exception as exc:
            log.exception("장애 %s 대화 실패", incident_id)
            raise AgentError(friendly_error(exc)) from exc
        finally:
            self._chatting.discard(incident_id)

    async def publish(self, incident_id: str) -> str:
        """완료된 장애를 지식 베이스에 등록해 다음 장애의 검색 대상으로 만든다."""
        incident = self.store.get(incident_id)
        if incident["status"] != "completed":
            raise Conflict("완료된 장애만 등록할 수 있습니다.")
        values = (await self.graph.aget_state(self._config(incident_id))).values
        body = values["report"].split("\n## 부록:")[0]
        body = re.sub(r"^# .*\n", "", body.strip() + "\n")
        title = re.sub(r"\s+", " ", incident["title"])
        services = re.sub(r"\s+", " ", ", ".join(values["triage"]["affected_services"]))
        folder = self.settings.var_dir / "knowledge"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{incident_id}.md").write_text(
            f"---\nid: {incident_id}\ntitle: {title}\ntype: incident\nservices: {services}\n---\n{body}", encoding="utf-8"
        )
        await asyncio.to_thread(self.kb.reload)
        self.store.update(incident_id, published=1)
        return incident_id

    async def shutdown(self) -> None:
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
