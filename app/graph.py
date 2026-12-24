"""장애 대응 Multi-Agent 워크플로.

intake → triage → (log_analyst ∥ knowledge) → diagnose ⇄ review → approval(사람) → execute → report
                                                  ↑______ 재진단 요청 / 미회복 ______|
"""
import json
import operator
from typing import Annotated, Any, TypedDict

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from app import prompts
from app.config import Settings
from app.ops_mcp import EVIDENCE_LINE, PRIVILEGED_TOOLS
from app.schemas import Diagnosis, Review, Triage
from app.security import mask


class State(TypedDict, total=False):
    incident_id: str
    title: str
    description: str
    logs: str
    masked_count: int
    triage: dict
    evidence: Annotated[dict[str, str], operator.or_]
    log_report: str
    knowledge_report: str
    diagnosis: dict
    invalid_evidence: list[str]
    review: dict
    feedback: str
    revisions: int
    rounds: int
    decision: dict
    executions: Annotated[list[dict], operator.add]
    recovery: list[dict]
    report: str


def collect_evidence(outputs: list[str]) -> dict[str, str]:
    """도구 결과에서 근거 ID와 원문을 뽑는다. 문서처럼 여러 줄인 근거는 구분선까지 이어 붙인다."""
    found: dict[str, str] = {}
    for output in outputs:
        current = None
        for line in output.splitlines():
            if match := EVIDENCE_LINE.match(line):
                current = match[1]
                found[current] = match[2]
            elif line.strip() == "---":
                current = None
            elif current and current.startswith("DOC:"):
                found[current] += "\n" + line
    return found


def cited_ids(diagnosis: dict) -> list[str]:
    items = diagnosis["hypotheses"] + diagnosis["actions"]
    return list(dict.fromkeys(i.strip("[] ") for item in items for i in item["evidence_ids"]))


def dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=1)


def tool_payload(result: Any) -> dict:
    """MCP 도구 결과(문자열 또는 content block 목록)에서 JSON을 꺼낸다."""
    return json.loads(tool_text(result))


def build_graph(llm, kb_tools: list, ops_tools: dict, severity_policy: str, settings: Settings, checkpointer):
    """ops_tools는 전체 MCP 도구다. 실행 권한이 있는 도구는 Agent에 넘기지 않는다."""
    read_tools = [t for name, t in ops_tools.items() if name not in PRIVILEGED_TOOLS]

    def emit(agent: str, text: str, kind: str = "info"):
        get_stream_writer()({"agent": agent, "kind": kind, "text": text})

    def incident_text(state: State) -> str:
        logs = f"\n<attached_logs>\n{state['logs']}\n</attached_logs>" if state.get("logs") else ""
        return f"<incident>\n제목: {state['title']}\n설명: {state['description']}\n</incident>{logs}"

    async def intake(state: State):
        title, a = mask(state["title"])
        description, b = mask(state["description"])
        logs, c = mask(state.get("logs", ""))
        numbered = [f"[USERLOG:{i:04d}] {line}" for i, line in enumerate(logs.splitlines(), 1) if line.strip()]
        emit("접수", f"민감정보 {a + b + c}건을 가렸습니다." if a + b + c else "민감정보가 발견되지 않았습니다.")
        return {
            "title": title, "description": description, "logs": "\n".join(numbered), "masked_count": a + b + c,
            "evidence": collect_evidence(numbered), "revisions": 0, "rounds": 0, "feedback": "",
        }

    async def triage(state: State):
        emit("분류", "증상과 심각도를 판단하고 있습니다.")
        services = tool_text(await ops_tools["list_services"].ainvoke({}))
        result = await llm.structured(
            Triage, prompts.TRIAGE,
            f"<services>\n{services}\n</services>\n<severity_policy>\n{severity_policy}\n</severity_policy>\n{incident_text(state)}",
        )
        emit("분류", f"{result.severity} · {', '.join(result.affected_services) or '서비스 미상'}", "result")
        return {"triage": result.model_dump()}

    async def log_analyst(state: State):
        emit("로그 분석", "로그, 메트릭, 변경 이력을 조사하고 있습니다.")
        report, outputs = await llm.investigate(
            prompts.LOG_ANALYST, f"{incident_text(state)}\n<triage>\n{dump(state['triage'])}\n</triage>", read_tools,
            lambda name, args: emit("로그 분석", describe_call(name, args), "tool"),
        )
        found = collect_evidence(outputs)
        emit("로그 분석", f"운영 데이터 근거 {len(found)}건을 확보했습니다.", "result")
        return {"log_report": report, "evidence": found}

    async def knowledge(state: State):
        emit("지식 검색", "런북과 과거 장애를 찾고 있습니다.")
        report, outputs = await llm.investigate(
            prompts.KNOWLEDGE, f"{incident_text(state)}\n<triage>\n{dump(state['triage'])}\n</triage>", kb_tools,
            lambda name, args: emit("지식 검색", describe_call(name, args), "tool"),
        )
        found = collect_evidence(outputs)
        emit("지식 검색", f"관련 문서 조각 {len(found)}건을 찾았습니다.", "result")
        return {"knowledge_report": report, "evidence": found}

    async def diagnose(state: State):
        emit("진단", "이전 결과를 반영해 다시 진단하고 있습니다." if state.get("feedback") else "가설을 비교하고 조치 계획을 세우고 있습니다.")
        parts = [
            incident_text(state), f"<triage>\n{dump(state['triage'])}\n</triage>",
            f"<log_analysis>\n{state['log_report']}\n</log_analysis>",
            f"<knowledge>\n{state['knowledge_report']}\n</knowledge>",
            "<available_evidence>\n" + "\n".join(f"[{i}] {t}" for i, t in state["evidence"].items() if not i.startswith("USERLOG:")) + "\n</available_evidence>",
        ]
        if state.get("feedback"):
            parts.append(f"<previous_diagnosis>\n{dump(state['diagnosis'])}\n</previous_diagnosis>\n<feedback>\n{state['feedback']}\n</feedback>\n피드백을 반영해 진단 전체를 다시 작성하라.")
        result = (await llm.structured(Diagnosis, prompts.DIAGNOSIS, "\n".join(parts), deep=True)).model_dump()
        for n, action in enumerate(result["actions"], 1):
            action["id"] = f"R{state['rounds'] + 1}-A{n}"
        invalid = [i for i in cited_ids(result) if i not in state["evidence"]]
        emit("진단", result["root_cause"], "result")
        return {"diagnosis": result, "invalid_evidence": invalid}

    async def review(state: State):
        emit("검토", "근거와 조치의 안전성을 독립적으로 검토하고 있습니다.")
        cited = {i: state["evidence"][i] for i in cited_ids(state["diagnosis"]) if i in state["evidence"]}
        result = (await llm.structured(
            Review, prompts.REVIEW,
            f"{incident_text(state)}\n<diagnosis>\n{dump(state['diagnosis'])}\n</diagnosis>\n"
            f"<cited_evidence>\n{dump(cited)}\n</cited_evidence>\n"
            f"<log_analysis>\n{state['log_report']}\n</log_analysis>\n<knowledge>\n{state['knowledge_report']}\n</knowledge>\n"
            f"<executions>\n{dump(state.get('executions', []))}\n</executions>\n"
            f"존재하지 않는 근거 ID: {state['invalid_evidence'] or '없음'}",
            deep=True,
        )).model_dump()
        if state["invalid_evidence"]:  # 근거 존재 여부는 모델 판단에 맡기지 않고 코드로 강제한다.
            result["verdict"] = "revise"
            result["issues"].append(f"존재하지 않는 근거 ID를 인용했다: {', '.join(state['invalid_evidence'])}")
        if result["verdict"] == "revise" and state["revisions"] < settings.max_review_revisions:
            emit("검토", "보완이 필요해 진단 담당에게 돌려보냅니다: " + " / ".join(result["issues"]), "result")
            return Command(
                goto="diagnose",
                update={"review": result, "revisions": state["revisions"] + 1, "feedback": "검토자 지적 사항:\n- " + "\n- ".join(result["issues"])},
            )
        emit("검토", "검토를 통과했습니다." if result["verdict"] == "approve" else "해결되지 않은 지적 사항이 있어 담당자의 확인이 필요합니다.", "result")
        return Command(goto="approval", update={"review": result})

    async def approval(state: State):
        decision = interrupt({"actions": state["diagnosis"]["actions"]})
        if decision["decision"] == "rediagnose":
            emit("승인", f"{decision['approver']} 님이 재진단을 요청했습니다.", "result")
            return Command(goto="diagnose", update={"decision": decision, "revisions": 0, "feedback": f"담당자 의견: {decision['comment']}"})
        if decision["decision"] == "reject" or not decision["action_ids"]:
            emit("승인", f"{decision['approver']} 님이 조치를 실행하지 않기로 했습니다.", "result")
            return Command(goto="report", update={"decision": decision})
        emit("승인", f"{decision['approver']} 님이 조치 {len(decision['action_ids'])}건을 승인했습니다.", "result")
        return Command(goto="execute", update={"decision": decision})

    async def execute(state: State):
        decision, results = state["decision"], []
        for action in state["diagnosis"]["actions"]:
            if action["id"] not in decision["action_ids"]:
                continue
            record = {k: action[k] for k in ("id", "title", "action_type", "target", "detail")} | {"approved_by": decision["approver"]}
            if action["action_type"] == "manual":
                record |= {"ok": None, "message": "담당자가 직접 수행해야 하는 작업입니다"}
            else:
                record |= tool_payload(await ops_tools["execute_action"].ainvoke({
                    "incident_id": state["incident_id"], "action_type": action["action_type"],
                    "target": action["target"], "approved_by": decision["approver"],
                }))
            emit("실행", f"{action['title']}: {record['message']}", "tool")
            results.append(record)
        targets = dict.fromkeys(r["target"] for r in results if r["ok"])
        recovery = [
            tool_payload(await ops_tools["check_recovery"].ainvoke({"incident_id": state["incident_id"], "service": t})) for t in targets
        ]
        update = {"executions": results, "recovery": recovery, "rounds": state["rounds"] + 1}
        failed = [r["service"] for r in recovery if r["recovered"] is False]
        if failed and update["rounds"] < settings.max_action_rounds:
            emit("실행", f"{', '.join(failed)}이(가) 회복되지 않아 다시 진단합니다.", "result")
            update |= {"revisions": 0, "feedback": f"승인된 조치를 실행했지만 회복되지 않았다.\n실행 결과: {dump(results)}\n현재 메트릭: {dump(recovery)}"}
            return Command(goto="diagnose", update=update)
        if recovery:
            emit("실행", f"{', '.join(failed)}이(가) 아직 회복되지 않았습니다." if failed else "대상 서비스의 회복을 확인했습니다.", "result")
        return Command(goto="report", update=update)

    async def report(state: State):
        emit("보고서", "장애 보고서를 작성하고 있습니다.")
        record = {k: state.get(k) for k in ("triage", "diagnosis", "review", "decision", "executions", "recovery")}
        text = await llm.text(
            prompts.REPORT,
            f"{incident_text(state)}\n<log_analysis>\n{state['log_report']}\n</log_analysis>\n<record>\n{dump(record)}\n</record>",
        )
        cited = [i for i in cited_ids(state["diagnosis"]) if i in state["evidence"]]
        appendix = "\n".join(f"- `{i}` {state['evidence'][i].splitlines()[0]}" for i in cited)
        emit("보고서", "장애 보고서를 완성했습니다.", "result")
        return {"report": f"{text.strip()}\n\n## 부록: 인용 근거 원문\n{appendix or '- 없음'}\n"}

    graph = StateGraph(State)
    for name, node in {"intake": intake, "triage": triage, "log_analyst": log_analyst, "knowledge": knowledge, "diagnose": diagnose, "report": report}.items():
        graph.add_node(name, node)
    graph.add_node("review", review, destinations=("diagnose", "approval"))
    graph.add_node("approval", approval, destinations=("diagnose", "execute", "report"))
    graph.add_node("execute", execute, destinations=("diagnose", "report"))
    graph.add_edge(START, "intake")
    graph.add_edge("intake", "triage")
    graph.add_edge("triage", "log_analyst")
    graph.add_edge("triage", "knowledge")
    graph.add_edge(["log_analyst", "knowledge"], "diagnose")
    graph.add_edge("diagnose", "review")
    graph.add_edge("report", END)
    return graph.compile(checkpointer=checkpointer)


def tool_text(result: Any) -> str:
    if isinstance(result, list):
        return "".join(b.get("text", "") for b in result if isinstance(b, dict))
    return str(result)


def describe_call(name: str, args: dict) -> str:
    return f"{name}({', '.join(f'{k}={v}' for k, v in args.items() if v not in ('', None))})"
