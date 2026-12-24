"""운영 시스템 MCP 서버(stdio).

지금은 data/ops의 시뮬레이션 데이터를 사용한다. 실제 환경에서는 각 함수 안을
로그 플랫폼, 모니터링, 배포 시스템 API 호출로 바꾸면 Agent 코드는 그대로 쓸 수 있다.
"""
import json
import re
import sqlite3
from datetime import datetime

from mcp.server.fastmcp import FastMCP

from app.config import get_settings

settings = get_settings()
OPS = settings.data_dir / "ops"
ACTIONS = {"rollback_deployment", "restart_service", "scale_out", "disable_feature_flag", "renew_certificate"}
mcp = FastMCP("ops", log_level="WARNING")


def load(name: str):
    return json.loads((OPS / f"{name}.json").read_text(encoding="utf-8"))


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(settings.var_dir / "ops_audit.db")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS actions(id INTEGER PRIMARY KEY, incident_id TEXT, action_type TEXT, target TEXT, approved_by TEXT, at TEXT)"
    )
    return conn


def unknown(service: str) -> str:
    return f"'{service}'은(는) 등록되지 않은 서비스입니다. 등록된 서비스: {', '.join(load('topology'))}"


@mcp.tool()
def list_services() -> str:
    """등록된 모든 서비스의 이름, 설명, 담당 조직을 조회한다."""
    return "\n".join(f"{n}: {s['description']} (Tier {s['tier']}, {s['owner']})" for n, s in load("topology").items())


@mcp.tool()
def search_logs(service: str, keyword: str = "", min_level: str = "WARN", limit: int = 30) -> str:
    """서비스 로그를 시간순으로 검색한다.

    keyword는 대소문자를 구분하지 않는 부분 문자열이다. min_level은 INFO, WARN, ERROR 중 하나다.
    각 줄 앞의 [LOG:...]가 근거로 인용할 ID다.
    """
    if service not in load("topology"):
        return unknown(service)
    levels = ["INFO", "WARN", "ERROR"]
    floor = levels.index(min_level.upper()) if min_level.upper() in levels else 1
    limit = max(1, min(limit, 80))
    hits = []
    for number, line in enumerate((OPS / "logs" / f"{service}.log").read_text(encoding="utf-8").splitlines(), 1):
        level = line.split(" ", 2)[1]
        if levels.index(level) >= floor and keyword.lower() in line.lower():
            hits.append(f"[LOG:{service}:{number:04d}] {line}")
    if not hits:
        return "조건에 맞는 로그가 없습니다."
    note = f"\n(전체 {len(hits)}건 중 앞의 {limit}건만 표시. keyword로 좁혀서 다시 조회하세요)" if len(hits) > limit else ""
    return "\n".join(hits[:limit]) + note


@mcp.tool()
def get_metrics(service: str) -> str:
    """장애 전후의 에러율, p95 지연, CPU, 메모리, DB 커넥션 수를 시계열로 조회한다."""
    if service not in load("topology"):
        return unknown(service)
    rows = load("metrics")[service]
    return "\n".join(
        f"[METRIC:{service}:{i}] {r['time']} error={r['error_rate_pct']}% p95={r['p95_latency_ms']}ms "
        f"cpu={r['cpu_pct']}% mem={r['memory_pct']}% db_active={r['db_pool_active']}"
        for i, r in enumerate(rows, 1)
    )


@mcp.tool()
def get_recent_changes(service: str) -> str:
    """배포, 기능 플래그, 설정 변경 이력을 최신순으로 조회한다."""
    if service not in load("topology"):
        return unknown(service)
    rows = sorted((c for c in load("changes") if c["service"] == service), key=lambda c: c["time"], reverse=True)
    return "\n".join(
        f"[CHANGE:{c['id']}] {c['time']} {c['type']} {c['summary']} (되돌릴 대상: {c['rollback_to']})" for c in rows
    ) or "변경 이력이 없습니다."


@mcp.tool()
def get_service_topology(service: str) -> str:
    """서비스의 의존 관계와 이 서비스를 사용하는 시스템을 조회한다."""
    info = load("topology").get(service)
    if not info:
        return unknown(service)
    return (
        f"[TOPO:{service}] {info['description']}, Tier {info['tier']}, 담당 {info['owner']}, "
        f"의존: {', '.join(info['depends_on']) or '없음'}, 사용처: {', '.join(info['used_by']) or '없음'}"
    )


@mcp.tool()
def execute_action(incident_id: str, action_type: str, target: str, approved_by: str) -> str:
    """승인된 조치를 시뮬레이션 환경에서 실행하고 감사 로그에 남긴다. LLM Agent에는 제공하지 않는다."""
    if not approved_by.strip():
        return json.dumps({"ok": False, "message": "승인자가 없어 실행을 거부했습니다"}, ensure_ascii=False)
    if action_type not in ACTIONS or target not in load("topology"):
        return json.dumps({"ok": False, "message": f"실행할 수 없는 조치입니다: {action_type} → {target}"}, ensure_ascii=False)
    now = datetime.now().isoformat(timespec="seconds")
    conn = db()
    with conn:
        conn.execute(
            "INSERT INTO actions(incident_id, action_type, target, approved_by, at) VALUES(?,?,?,?,?)",
            (incident_id, action_type, target, approved_by, now),
        )
    conn.close()
    return json.dumps({"ok": True, "message": f"{target}에 {action_type} 실행 완료 (시뮬레이션)", "at": now}, ensure_ascii=False)


@mcp.tool()
def check_recovery(incident_id: str, service: str) -> str:
    """조치 후 현재 메트릭과 회복 여부를 확인한다."""
    if service not in load("topology"):
        return json.dumps({"service": service, "recovered": None, "message": "메트릭을 조회할 수 없는 서비스입니다"}, ensure_ascii=False)
    latest = {k: v for k, v in load("metrics")[service][-1].items() if k != "time"}
    fault = load("simulator").get(service)
    if fault is None:
        return json.dumps({"service": service, "recovered": True, "before": latest, "after": latest})
    conn = db()
    done = {r[0] for r in conn.execute("SELECT action_type FROM actions WHERE incident_id=? AND target=?", (incident_id, service))}
    conn.close()
    recovered = bool(done & set(fault["fix"]))
    return json.dumps({"service": service, "recovered": recovered, "before": latest, "after": fault["recovered"] if recovered else latest})


# 운영 환경을 바꾸거나 실행 결과를 다루는 도구. LLM Agent에 전달되는 목록에서 제외한다.
PRIVILEGED_TOOLS = {"execute_action", "check_recovery"}
EVIDENCE_LINE = re.compile(r"^\[((?:LOG|METRIC|CHANGE|TOPO|DOC|USERLOG):[^\]\s]+)\]\s*(.*)$")

if __name__ == "__main__":
    mcp.run()
