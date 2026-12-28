"""OpsPilot 화면. 모든 처리는 API가 담당하고 이 파일은 표시와 입력만 맡는다."""
import os
import time
from html import escape
from pathlib import Path

import httpx
import streamlit as st
from backend import healthy, start_local_api
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")
API = os.environ.get("API_URL") or "http://127.0.0.1:8000"
STATUS = {"running": "분석 중", "awaiting_approval": "승인 대기", "completed": "완료", "failed": "중단됨"}
STEPS = ["접수", "분류", "로그 분석", "지식 검색", "진단", "검토", "승인", "실행", "보고서"]
LEVEL = {"high": "높음", "medium": "보통", "low": "낮음"}
ACTION = {
    "rollback_deployment": "배포 롤백", "restart_service": "서비스 재시작", "scale_out": "서버 증설",
    "disable_feature_flag": "기능 플래그 끄기", "renew_certificate": "인증서 갱신", "manual": "수동 작업",
}
DOC_TYPE = {"runbook": "런북", "incident": "과거 장애", "policy": "정책"}

MENU = {"home": "홈", "incidents": "장애 목록", "knowledge": "지식 베이스"}

st.set_page_config(page_title="OpsPilot | 장애 대응 센터", page_icon="🛟", layout="wide", initial_sidebar_state="collapsed")
st.html(Path(__file__).with_name("style.css"))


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


def go(view: str, incident_id: str | None = None):
    """화면을 옮기고 주소에도 남긴다. 새로고침하거나 링크를 공유해도 같은 화면이 열린다."""
    st.session_state.view, st.session_state.incident_id = view, incident_id
    st.query_params.clear()
    if incident_id:
        st.query_params["incident"] = incident_id
    elif view != "home":
        st.query_params["page"] = view


def start_sample(sample: dict):
    st.session_state.title, st.session_state.description = sample["title"], sample["description"]
    go("new")


def badge(kind: str, text: str) -> str:
    return f'<span class="badge {escape(kind)}">{escape(text)}</span>'


def heading(title: str, text: str = ""):
    st.html(f'<div class="title"><h1>{escape(title)}</h1><p>{escape(text)}</p></div>')


def navigation():
    with st.container(key="nav", horizontal=True, vertical_alignment="center"):
        st.html(f'<div class="brand"><i></i>OpsPilot</div>', width="content")
        for view, label in MENU.items():
            prefix = "on" if st.session_state.view == view else "to"
            st.button(label, key=f"{prefix}_{view}", type="tertiary", on_click=go, args=(view,))
        st.space("stretch")
        st.button("장애 접수", key="to_new", type="primary", on_click=go, args=("new",))


def footer(health: dict):
    st.html(f"""<div class="foot"><b>OpsPilot</b> 가상 쇼핑몰의 장애 대응 센터<br>
        서비스, 로그, 지표는 모두 가상 데이터이며 조치도 시뮬레이션으로 실행됩니다.<br>
        AI 모델 {escape(health["model"])} / 지식 문서 {health["documents"]}건 / 운영 도구 {len(health["mcp_tools"])}개</div>""")
    if health["search_mode"] != "hybrid":
        st.warning("임베딩 모델을 불러오지 못해 키워드 검색만 사용합니다.")


def sparkline(values: list[float]) -> str:
    top = max(max(values), 5)
    bars = "".join(f'<i style="height:{max(v / top * 28, 2):.0f}px"></i>' for v in values)
    return f'<div class="spark{" bad" if values[-1] >= 10 else ""}" aria-hidden="true">{bars}</div>'


def service_board(services: list[dict]):
    rows = ""
    for item in sorted(services, key=lambda s: -s["error_rates"][-1]):
        rate = item["error_rates"][-1]
        state = '<span class="down">장애</span>' if rate >= 10 else '<span class="up">정상</span>'
        rows += (f'<div class="row"><div>{escape(item["description"])}<small>{escape(item["name"])}</small></div>'
                 f'{sparkline(item["error_rates"])}<div class="num">{rate:g}%</div>{state}</div>')
    st.html(f'<div class="board"><header>서비스 현황<span>장애 시점의 가상 에러율</span></header>{rows}</div>')


def incident_rows(items: list[dict]):
    for item in items:
        with st.container(key=f"row_{item['id']}", horizontal=True, vertical_alignment="center"):
            st.html(badge(item["severity"], item["severity"] or "분류 전"), width="content")
            st.button(item["title"], key=item["id"], type="tertiary", on_click=go, args=("incident", item["id"]))
            st.space("stretch")
            st.html(f"<small>{item['created_at'].replace('T', ' ')[:16]}</small>", width="content")
            st.html(badge(item["status"], STATUS[item["status"]]), width="content")


def home_page():
    services, samples = attempt("GET", "/api/services") or [], attempt("GET", "/api/samples") or []
    with st.container(key="hero"):
        left, right = st.columns([1.05, 1], gap="large", vertical_alignment="center")
        with left:
            st.html("""<div class="hero"><h1>장애 원인은 근거로 찾고, 조치는 사람이 승인합니다</h1>
                <p>증상만 알려 주세요. AI Agent들이 로그와 지표, 변경 이력, 과거 장애를 함께 조사해 원인과 조치를 제안합니다.</p></div>""")
            with st.container(horizontal=True):
                st.button("장애 접수하기", type="primary", on_click=go, args=("new",))
                st.button("처리한 장애 보기", on_click=go, args=("incidents",))
        with right:
            if services:
                service_board(services)

    st.html('<div class="section"><h2>가상 장애로 체험하기</h2><p>실제로 자주 겪는 상황을 본떠 만들었습니다. 하나를 고르면 내용이 채워집니다.</p></div>')
    names = [s["name"] for s in services]
    for number, (column, sample) in enumerate(zip(st.columns(len(samples) or 1), samples)):
        with column, st.container(key=f"card_{number}"):
            service = next((n for n in names if n in sample["description"]), "")
            st.html(f'<div class="scene"><small>{escape(service)}</small><h3>{escape(sample["title"])}</h3><p>{escape(sample["description"])}</p></div>')
            st.button("이 장애 분석하기", key=f"sample_{number}", width="stretch", on_click=start_sample, args=(sample,))

    st.html("""<div class="section"><h2>접수부터 보고서까지</h2></div><ol class="flow">
        <li><b>접수</b>개인정보를 가리고 등급과 영향 서비스를 정합니다.</li><li><b>조사</b>로그 분석과 지식 검색을 동시에 진행합니다.</li>
        <li><b>진단</b>가설을 비교하고 별도의 검토 Agent가 다시 확인합니다.</li><li><b>승인</b>담당자가 고른 조치만 실행하고 회복을 확인합니다.</li>
        <li><b>보고서</b>타임라인과 재발 방지 대책을 정리해 남깁니다.</li></ol>
        <div class="proof"><div><b>10 / 10</b>원인을 맞힌 장애</div><div><b>9 / 10</b>조치까지 정확한 장애</div>
        <p>직접 만든 가상 장애 10건을 한 번씩 진단한 결과입니다. 실제 운영 환경의 정확도는 아닙니다.</p></div>""")

    items = attempt("GET", "/api/incidents") or []
    if items:
        st.html('<div class="section"><h2>최근 장애</h2></div>')
        incident_rows(items[:5])


def incidents_page():
    heading("장애 목록", "접수한 장애의 진행 상황과 결과를 확인합니다.")
    items = attempt("GET", "/api/incidents")
    if items is None:
        return
    chosen = st.segmented_control("상태", ["전체", *STATUS.values()], default="전체", label_visibility="collapsed")
    shown = [i for i in items if chosen in (None, "전체", STATUS[i["status"]])]
    incident_rows(shown)
    if not shown:
        st.info("아직 접수된 장애가 없습니다. 오른쪽 위의 '장애 접수'로 시작하세요." if not items else "이 상태의 장애가 없습니다.")


def new_page():
    heading("어떤 장애가 발생했나요?", "증상을 적으면 원인과 조치 계획을 제안합니다. 승인 전에는 어떤 조치도 실행하지 않습니다.")
    form, side = st.columns([1.9, 1], gap="large")
    with side:
        st.subheader("가상 장애 불러오기")
        for sample in attempt("GET", "/api/samples") or []:
            st.button(sample["title"], width="stretch", on_click=start_sample, args=(sample,))
        st.caption("이 서비스는 가상 쇼핑몰의 데이터로 동작합니다. 로그를 첨부할 때도 가상으로 만든 로그를 넣어 주세요.")
    with form, st.form("incident"):
        title = st.text_input("제목", key="title", max_chars=120, placeholder="예: 결제 승인 API 5xx 급증")
        description = st.text_area("증상", key="description", height=170, max_chars=5000, placeholder="언제부터, 어떤 서비스에서, 어떤 증상이 있는지 적어 주세요.")
        upload = st.file_uploader("가상 로그 첨부 (선택, 6만 자 이내)", type=["log", "txt"])
        if st.form_submit_button("분석 시작", type="primary"):
            logs = upload.getvalue().decode("utf-8", errors="replace") if upload else ""
            if len(logs) > 60000:
                st.error(f"첨부 로그가 {len(logs):,}자입니다. 장애 시각 전후만 남겨 6만 자 이내로 줄여 주세요.")
            elif created := attempt("POST", "/api/incidents", json={"title": title, "description": description, "logs": logs}):
                go("incident", created["id"])
                st.rerun()


def evidence_list(ids: list[str], evidence: dict):
    with st.expander(f"근거 {len(ids)}건 보기"):
        for raw in ids:
            key = raw.strip("[] ")
            st.markdown(f"**{key}**")
            st.code(evidence.get(key, "원문을 확인할 수 없는 근거입니다."), language=None, wrap_lines=True)


def progress(data: dict):
    done = {e["agent"] for e in data["events"]}
    current = data["events"][-1]["agent"] if data["events"] and data["status"] == "running" else ""
    st.html('<ol class="steps">' + "".join(f'<li class="{"now" if s == current else "done" if s in done else ""}">{s}</li>' for s in STEPS) + "</ol>")


def timeline(events: list[dict]):
    rows = "".join(f'<li><time>{e["at"][11:]}</time><b>{escape(e["agent"])}</b><span class="{escape(e["kind"])}">{escape(e["text"])}</span></li>' for e in events)
    st.html(f'<ol class="log">{rows}</ol>')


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
    st.html(f'<div class="cause">{escape(data["raw_cause"])}</div>')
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
            st.markdown(f"{':green-badge[완료]' if item['ok'] else ':gray-badge[수동]' if item['ok'] is None else ':red-badge[실패]'} **{item['title']}** · {item['target']} · 승인 {item['approved_by']}  \n{item['message']}")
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
    st.html(f"""<div class="title">{badge(data["severity"], data["severity"] or "분류 전")} {badge(data["status"], STATUS[data["status"]])}
        <h1>{escape(data["title"])}</h1><p>{escape(incident_id)}, {data["created_at"].replace("T", " ")} 접수</p></div>""")
    # HTML로 보여 주는 값과 원문이 필요한 값은 Markdown용 변환을 하지 않는다.
    raw = {"evidence": data["evidence"], "raw_report": data["report"], "events": data["events"], "raw_cause": (data["diagnosis"] or {}).get("root_cause", "")}
    data = escape_tilde(data) | raw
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
    heading("지식 베이스", "런북, 과거 장애, 운영 정책을 뜻과 키워드로 함께 검색합니다.")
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


def connect() -> dict:
    """분석 서버에 연결한다. 같은 컴퓨터의 서버가 꺼져 있으면 켜고 준비될 때까지 기다린다."""
    global API
    API = st.session_state.get("api", API)  # 한 번 찾은 서버를 계속 쓴다
    if health := healthy(API):
        return health
    if not API.startswith(("http://127.0.0.1", "http://localhost")):
        st.error(f"분석 서버({API})에 연결할 수 없습니다.")
        st.button("다시 연결")
        st.stop()
    API, process = start_local_api()
    with st.spinner("분석 서버를 준비하고 있습니다. 처음 실행할 때는 몇 분 걸릴 수 있습니다."):
        while process.poll() is None:
            if health := healthy(API):
                st.session_state.api = API
                return health
            time.sleep(1)
    start_local_api.clear()
    st.error("분석 서버를 시작하지 못했습니다. var/api.log 파일에서 원인을 확인하세요.")
    st.button("다시 시도")
    st.stop()


health_info = connect()
if "view" not in st.session_state:
    linked, page = st.query_params.get("incident"), st.query_params.get("page")
    st.session_state.view = "incident" if linked else page if page in (*MENU, "new") else "home"
    st.session_state.incident_id = linked
navigation()
if st.session_state.view == "incident":
    incident_page(st.session_state.incident_id)
else:
    {"home": home_page, "incidents": incidents_page, "knowledge": knowledge_page, "new": new_page}[st.session_state.view]()
footer(health_info)
