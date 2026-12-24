"""OpsPilot 화면. 모든 처리는 API가 담당하고 이 파일은 표시와 입력만 맡는다."""
import os
from pathlib import Path

import httpx
import streamlit as st
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")
API = os.environ.get("API_URL") or "http://127.0.0.1:8000"
STATUS = {"running": "🔵 분석 중", "awaiting_approval": "🟠 승인 대기", "completed": "🟢 완료", "failed": "🔴 중단됨"}
STEPS = ["접수", "분류", "로그 분석", "지식 검색", "진단", "검토", "승인", "실행", "보고서"]
LEVEL = {"high": "높음", "medium": "보통", "low": "낮음"}
ACTION = {
    "rollback_deployment": "배포 롤백", "restart_service": "서비스 재시작", "scale_out": "서버 증설",
    "disable_feature_flag": "기능 플래그 끄기", "renew_certificate": "인증서 갱신", "manual": "수동 작업",
}
DOC_TYPE = {"runbook": "런북", "incident": "과거 장애", "policy": "정책"}

st.set_page_config(page_title="OpsPilot · 장애 대응", page_icon="🛟", layout="wide")


class ApiError(Exception):
    pass


def api(method: str, path: str, *, timeout: float = 15, **kwargs):
    try:
        response = httpx.request(method, API + path, timeout=timeout, **kwargs)
    except httpx.TimeoutException as exc:
        raise ApiError("응답 시간이 초과됐습니다. 잠시 후 다시 시도해 주세요.") from exc
    except httpx.HTTPError as exc:
        raise ApiError(f"API 서버({API})에 연결할 수 없습니다. `python run.py`로 서버를 실행했는지 확인하세요.") from exc
    if response.is_error:
        try:
            detail = response.json()["detail"]
        except (ValueError, KeyError):
            detail = f"서버 오류({response.status_code})"
        raise ApiError("입력값을 확인해 주세요. 제목은 2자 이상, 설명은 5자 이상이어야 합니다." if isinstance(detail, list) else detail)
    return response.json()


def attempt(method: str, path: str, **kwargs):
    """실패하면 오류를 화면에 표시하고 None을 반환한다."""
    try:
        return api(method, path, **kwargs)
    except ApiError as exc:
        st.error(str(exc))
        return None


def escape_tilde(value):
    """'08:40~08:55' 같은 범위 표시가 Markdown 취소선으로 바뀌지 않게 한다."""
    if isinstance(value, str):
        return value.replace("~", "\\~")
    if isinstance(value, list):
        return [escape_tilde(v) for v in value]
    if isinstance(value, dict):
        return {k: escape_tilde(v) for k, v in value.items()}
    return value


def open_incident(incident_id: str | None):
    st.session_state.view = "incident" if incident_id else "new"
    st.session_state.incident_id = incident_id
    if incident_id:
        st.query_params["incident"] = incident_id  # 새로고침하거나 링크를 공유해도 같은 장애를 연다
    else:
        st.query_params.clear()


def fill_sample(sample: dict):
    st.session_state.title, st.session_state.description = sample["title"], sample["description"]


def sidebar(health: dict):
    with st.sidebar:
        st.title("🛟 OpsPilot")
        st.caption("근거로 진단하고 승인받아 조치하는 장애 대응 Agent")
        st.button("새 장애 접수", type="primary", width="stretch", on_click=open_incident, args=(None,))
        if st.button("지식 베이스", width="stretch"):
            st.query_params.clear()
            st.session_state.view = "knowledge"
        st.subheader("최근 장애")
        items = attempt("GET", "/api/incidents") or []
        if not items:
            st.caption("아직 접수된 장애가 없습니다.")
        for item in items[:20]:
            label = f"{STATUS[item['status']].split()[0]} {item['severity'] or '분류 전'} · {item['title']}"
            st.button(label, key=item["id"], width="stretch", on_click=open_incident, args=(item["id"],))
        st.divider()
        st.caption(f"모델 {health['model']} · 문서 {health['documents']}건 · MCP 도구 {len(health['mcp_tools'])}개")
        if health["search_mode"] != "hybrid":
            st.warning("임베딩 모델을 불러오지 못해 키워드 검색만 사용합니다.")


def new_page(provider: str):
    st.header("어떤 장애가 발생했나요?")
    st.write("증상을 알려 주시면 로그와 과거 장애를 조사해 원인과 조치 계획을 제안합니다. 승인 전에는 어떤 조치도 실행하지 않습니다.")
    samples = attempt("GET", "/api/samples") or []
    if samples:
        st.caption("예시로 시작하기 (가상의 운영 환경)")
        for column, sample in zip(st.columns(len(samples)), samples):
            column.button(sample["title"], width="stretch", on_click=fill_sample, args=(sample,))
    if provider == "gemini":
        st.warning("무료 Gemini API에 보낸 내용은 Google의 제품 개선에 쓰일 수 있습니다. 실제 회사 로그나 고객 정보는 입력하지 마세요.")
    with st.form("incident"):
        title = st.text_input("제목", key="title", max_chars=120, placeholder="예: 결제 승인 API 5xx 급증")
        description = st.text_area("증상", key="description", height=130, max_chars=5000, placeholder="언제부터, 어떤 서비스에서, 어떤 증상이 있는지 적어 주세요.")
        upload = st.file_uploader("로그 첨부 (선택, 6만 자 이내)", type=["log", "txt"])
        st.caption("이메일, 전화번호, 비밀번호, 토큰 등은 분석 전에 자동으로 가립니다.")
        if st.form_submit_button("분석 시작", type="primary"):
            logs = upload.getvalue().decode("utf-8", errors="replace") if upload else ""
            if len(logs) > 60000:
                st.error(f"첨부 로그가 {len(logs):,}자입니다. 장애 시각 전후만 남겨 6만 자 이내로 줄여 주세요.")
            elif created := attempt("POST", "/api/incidents", json={"title": title, "description": description, "logs": logs}):
                open_incident(created["id"])
                st.rerun()


def evidence_list(ids: list[str], evidence: dict):
    with st.expander(f"근거 {len(ids)}건 보기"):
        for raw in ids:
            key = raw.strip("[] ")
            st.markdown(f"**{key}**")
            st.code(evidence.get(key, "⚠️ 원문을 확인할 수 없는 근거입니다."), language=None, wrap_lines=True)


def progress(data: dict):
    done = {e["agent"] for e in data["events"]}
    current = data["events"][-1]["agent"] if data["events"] else ""
    marks = [f"**:blue[{s}]**" if s == current and data["status"] == "running" else f"✓ {s}" if s in done else f":gray[{s}]" for s in STEPS]
    st.markdown(" → ".join(marks))


def timeline(events: list[dict]):
    icon = {"info": "▫️", "tool": "🔧", "result": "✅", "error": "⚠️"}
    for event in events:
        body = f"`{event['text']}`" if event["kind"] == "tool" and "(" in event["text"] else event["text"]
        st.markdown(f"{icon[event['kind']]} :gray[{event['at'][11:]}] **{event['agent']}** {body}")


@st.fragment(run_every=1.5)
def live(incident_id: str):
    data = attempt("GET", f"/api/incidents/{incident_id}")
    if not data:
        return
    if data["status"] != "running":
        st.rerun()
    progress(data)
    with st.container(border=True):
        timeline(data["events"])
        st.caption("분석하고 있습니다. 다른 화면으로 이동해도 계속 진행됩니다.")


def diagnosis_tab(data: dict):
    diagnosis, evidence = data["diagnosis"], data["evidence"]
    st.subheader("근본 원인")
    st.info(diagnosis["root_cause"])
    st.markdown(f"**고객 영향** {diagnosis['customer_impact']}")
    st.markdown(f"**{data['triage']['severity']} 판단 근거** {data['triage']['severity_reason']}")
    st.subheader("검토한 가설")
    for rank, item in enumerate(diagnosis["hypotheses"], 1):
        with st.container(border=True):
            st.markdown(f"**{rank}. {item['title']}** · 확신도 {LEVEL[item['confidence']]}")
            st.write(item["reasoning"])
            st.caption(f"맞지 않는 사실: {item['counter_evidence']}")
            evidence_list(item["evidence_ids"], evidence)
    if diagnosis["open_questions"]:
        st.subheader("추가로 확인할 사항")
        st.markdown("\n".join(f"- {q}" for q in diagnosis["open_questions"]))


def recovery_panel(data: dict):
    names = {"error_rate_pct": ("에러율", "%"), "p95_latency_ms": ("p95 지연", "ms"), "memory_pct": ("메모리", "%"), "cpu_pct": ("CPU", "%")}
    for item in data["recovery"] or []:
        if item["recovered"] is None:
            st.warning(f"{item['service']}: {item['message']}")
            continue
        (st.success if item["recovered"] else st.error)(f"{item['service']}: {'회복 확인' if item['recovered'] else '아직 회복되지 않음'}")
        for column, (key, (label, unit)) in zip(st.columns(len(names)), names.items()):
            column.metric(label, f"{item['after'][key]:,}{unit}", f"{item['after'][key] - item['before'][key]:,.1f}{unit}", delta_color="off" if key == "cpu_pct" else "inverse")


def action_tab(data: dict):
    waiting = data["status"] == "awaiting_approval"
    if data["executions"]:
        st.subheader("실행 결과")
        st.caption("조치는 시뮬레이션 환경에서 실행됩니다.")
        for item in data["executions"]:
            st.markdown(f"{'✅' if item['ok'] else '👤' if item['ok'] is None else '⚠️'} **{item['title']}** · {item['target']} · 승인 {item['approved_by']}  \n{item['message']}")
        recovery_panel(data)
    review = data["review"]
    if waiting and review["verdict"] == "revise":
        st.warning("검토 단계의 지적 사항이 남아 있습니다.\n" + "\n".join(f"- {i}" for i in review["issues"]))
    st.subheader("승인할 조치를 선택하세요" if waiting else "조치 계획")
    selected = []
    for action in data["diagnosis"]["actions"]:
        with st.container(border=True):
            label = f"**{action['title']}** · {ACTION[action['action_type']]} · {action['target']} · 위험도 {LEVEL[action['risk']]}"
            if waiting:
                if st.checkbox(label, key=f"{data['id']}-{action['id']}"):
                    selected.append(action["id"])
            else:
                st.markdown(label)
            st.write(action["detail"])
            st.caption(f"이유: {action['rationale']}  \n되돌리는 방법: {action['rollback_plan']}")
            evidence_list(action["evidence_ids"], data["evidence"])
    with st.expander("독립 검토 결과"):
        st.markdown("\n".join(f"- {c}" for c in review["checks"]))
    if not waiting:
        return
    approver = st.text_input("승인자 이름", key="approver", max_chars=50)
    comment = st.text_area("의견 (재진단을 요청할 때는 필수)", key=f"comment-{data['id']}", max_chars=2000)
    ready = bool(approver.strip())
    approve, again, reject = st.columns(3)
    decision = None
    if approve.button(f"선택한 {len(selected)}건 승인하고 실행", type="primary", width="stretch", disabled=not (ready and selected)):
        decision = "approve"
    if again.button("의견을 반영해 재진단", width="stretch", disabled=not (ready and comment.strip())):
        decision = "rediagnose"
    if reject.button("실행하지 않고 보고서 작성", width="stretch", disabled=not ready):
        decision = "reject"
    if not ready:
        st.caption("승인자 이름을 입력하면 버튼이 활성화됩니다.")
    if decision and attempt("POST", f"/api/incidents/{data['id']}/decision", json={
        "decision": decision, "action_ids": selected if decision == "approve" else [], "approver": approver.strip(), "comment": comment,
    }):
        st.rerun()


def report_tab(data: dict):
    if not data["report"]:
        st.info("조치 여부를 결정하면 장애 보고서를 작성합니다.")
        return
    left, right = st.columns(2)
    left.download_button("Markdown으로 내려받기", data["raw_report"], f"{data['id']}.md", "text/markdown", width="stretch")
    if data["published"]:
        right.success("지식 베이스에 등록됐습니다. 다음 장애 분석부터 검색됩니다.")
    elif right.button("지식 베이스에 등록", type="primary", width="stretch"):
        if attempt("POST", f"/api/incidents/{data['id']}/publish", timeout=120):
            st.rerun()
    with st.container(border=True):
        st.markdown(data["report"])


def chat_tab(data: dict):
    st.caption("분석 결과를 바탕으로 답하며, 필요하면 로그와 문서를 추가로 조회합니다.")
    for item in data["chats"]:
        with st.chat_message(item["role"]):
            st.markdown(item["text"])
            if item["tools"]:
                st.caption("사용한 도구: " + ", ".join(item["tools"]))
    with st.form("chat", clear_on_submit=True, border=False):
        question = st.text_input("질문", placeholder="예: 재시작으로는 왜 해결되지 않나요?", max_chars=4000)
        if st.form_submit_button("보내기") and question.strip():
            with st.spinner("답변을 준비하고 있습니다."):
                answered = attempt("POST", f"/api/incidents/{data['id']}/chat", json={"message": question}, timeout=300)
            if answered:
                st.rerun()


def incident_page(incident_id: str):
    data = attempt("GET", f"/api/incidents/{incident_id}")
    if not data:
        return
    raw_report, evidence = data["report"], data["evidence"]
    data = escape_tilde(data) | {"evidence": evidence, "raw_report": raw_report}
    st.header(data["title"])
    st.caption(f"{STATUS[data['status']]} · {data['severity'] or '등급 분류 전'} · {incident_id} · 접수 {data['created_at'].replace('T', ' ')}")
    if data["status"] == "running":
        live(incident_id)
        return
    progress(data)
    if data["status"] == "failed":
        st.error(data["error"])
        if st.button("다시 시도", type="primary") and attempt("POST", f"/api/incidents/{incident_id}/retry"):
            st.rerun()
        timeline(data["events"])
        return
    tabs = st.tabs(["진단", "조치 승인" if data["status"] == "awaiting_approval" else "조치", "보고서", "질문하기", "진행 기록"])
    with tabs[0]:
        diagnosis_tab(data)
    with tabs[1]:
        action_tab(data)
    with tabs[2]:
        report_tab(data)
    with tabs[3]:
        chat_tab(data)
    with tabs[4]:
        timeline(data["events"])
        with st.expander("로그 분석 담당의 조사 결과"):
            st.markdown(data["log_report"])
        with st.expander("지식 검색 담당의 조사 결과"):
            st.markdown(data["knowledge_report"])


def knowledge_page():
    st.header("지식 베이스")
    query = st.text_input("검색", placeholder="예: 커넥션 풀이 고갈됐을 때 재시작해도 되나요?")
    data = attempt("GET", "/api/knowledge", params={"query": query})
    if not data:
        return
    if query.strip():
        for item in data["results"]:
            with st.container(border=True):
                st.markdown(f"**{item['title']}** › {item['section']}  \n:gray[{DOC_TYPE[item['type']]} · {item['doc_id']}]")
                st.markdown(item["text"])
        if not data["results"]:
            st.info("일치하는 문서가 없습니다. 다른 표현으로 검색해 보세요.")
        return
    st.dataframe(
        [{"종류": DOC_TYPE[d["type"]], "제목": d["title"], "관련 서비스": d["services"], "ID": d["id"]} for d in data["documents"]],
        hide_index=True, width="stretch",
    )


try:
    health_info = api("GET", "/health")
except ApiError as error:
    st.error(str(error))
    st.button("다시 연결")
    st.stop()

if "view" not in st.session_state:
    linked = st.query_params.get("incident")
    st.session_state.view, st.session_state.incident_id = ("incident" if linked else "new"), linked
sidebar(health_info)
if st.session_state.view == "knowledge":
    knowledge_page()
elif st.session_state.view == "incident":
    incident_page(st.session_state.incident_id)
else:
    new_page(health_info["provider"])
