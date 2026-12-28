"""FastAPI 진입점."""
import asyncio
import json
import logging
import os
import sys
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from app.config import ROOT, get_settings
from app.llm import LLM, AgentError
from app.rag import KnowledgeBase
from app.schemas import ChatIn, DecisionIn, IncidentIn
from app.service import Conflict, IncidentService
from app.store import Store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


def create_app(llm=None, embedder=None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings = get_settings()
        kb = await asyncio.to_thread(
            KnowledgeBase, [settings.data_dir / "knowledge", settings.var_dir / "knowledge"], settings.var_dir, settings.embedding_model, embedder
        )
        store = Store(settings.var_dir / "app.db")
        mcp = MultiServerMCPClient({"ops": {
            "transport": "stdio", "command": sys.executable, "args": ["-X", "utf8", "-m", "app.ops_mcp"], "cwd": str(ROOT),
            "env": {**os.environ, "VAR_DIR": str(settings.var_dir), "DATA_DIR": str(settings.data_dir)},
        }})
        async with mcp.session("ops") as session, AsyncSqliteSaver.from_conn_string(str(settings.var_dir / "checkpoints.db")) as saver:
            tools = {t.name: t for t in await load_mcp_tools(session)}
            app.state.service = IncidentService(settings, llm or LLM(settings), kb, store, tools, saver)
            yield
            await app.state.service.shutdown()
        store.close()

    app = FastAPI(title="OpsPilot API", description="근거 기반 장애 대응 Multi-Agent 서비스", version="1.0.0", lifespan=lifespan)

    def service(request: Request) -> IncidentService:
        return request.app.state.service

    def existing(incident_id: str, svc: IncidentService = Depends(service)) -> str:
        if not svc.store.get(incident_id):
            raise HTTPException(404, "장애를 찾을 수 없습니다.")
        return incident_id

    @app.exception_handler(Conflict)
    async def on_conflict(_, exc: Conflict):
        return JSONResponse({"detail": str(exc)}, 409)

    @app.exception_handler(AgentError)
    async def on_agent_error(_, exc: AgentError):
        return JSONResponse({"detail": str(exc)}, 502)

    @app.get("/health")
    async def health(svc: IncidentService = Depends(service)):
        return {
            "status": "ok", "provider": svc.settings.provider, "model": svc.settings.model, "light_model": svc.settings.light_model, "mcp_tools": sorted(svc.ops_tools),
            "documents": len(svc.kb.documents()), "search_mode": "hybrid" if svc.kb.semantic else "keyword_only",
        }

    @app.get("/api/samples")
    async def samples(svc: IncidentService = Depends(service)):
        return json.loads((svc.settings.data_dir / "ops" / "samples.json").read_text(encoding="utf-8"))

    @app.get("/api/services")
    async def services(svc: IncidentService = Depends(service)):
        """가상 서비스 목록과 장애 시점 지표."""
        load = lambda name: json.loads((svc.settings.data_dir / "ops" / f"{name}.json").read_text(encoding="utf-8"))
        metrics = load("metrics")
        return [
            {"name": name, "description": info["description"], "error_rates": [m["error_rate_pct"] for m in metrics[name]]}
            for name, info in load("topology").items()
        ]

    @app.get("/api/incidents")
    async def incidents(svc: IncidentService = Depends(service)):
        return svc.store.recent()

    @app.post("/api/incidents", status_code=202)
    async def create(data: IncidentIn, svc: IncidentService = Depends(service)):
        return {"id": await svc.create(data)}

    @app.get("/api/incidents/{incident_id}")
    async def detail(incident_id: str = Depends(existing), svc: IncidentService = Depends(service)):
        return await svc.detail(incident_id)

    @app.post("/api/incidents/{incident_id}/decision", status_code=202)
    async def decide(data: DecisionIn, incident_id: str = Depends(existing), svc: IncidentService = Depends(service)):
        await svc.decide(incident_id, data)
        return {"ok": True}

    @app.post("/api/incidents/{incident_id}/retry", status_code=202)
    async def retry(incident_id: str = Depends(existing), svc: IncidentService = Depends(service)):
        await svc.retry(incident_id)
        return {"ok": True}

    @app.post("/api/incidents/{incident_id}/chat")
    async def chat(data: ChatIn, incident_id: str = Depends(existing), svc: IncidentService = Depends(service)):
        return {"answer": await svc.chat(incident_id, data.message)}

    @app.post("/api/incidents/{incident_id}/publish")
    async def publish(incident_id: str = Depends(existing), svc: IncidentService = Depends(service)):
        return {"document_id": await svc.publish(incident_id)}

    @app.get("/api/knowledge")
    async def knowledge(query: str = "", svc: IncidentService = Depends(service)):
        if not query.strip():
            return {"documents": svc.kb.documents(), "results": []}
        found = await asyncio.to_thread(svc.kb.search, query)
        return {"documents": svc.kb.documents(), "results": [c.__dict__ for c in found]}

    return app


app = create_app()
