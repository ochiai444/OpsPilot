"""가상 장애 10건으로 진단 정확도를 평가하고 docs/평가결과.md에 저장한다.

실행: python eval/run_eval.py          (중단되면 다시 실행해 이어서 진행)
      python eval/run_eval.py --check  (LLM 없이 데이터와 채점 로직만 검사)
서버를 켤 필요가 없고, 기존 데이터(data/, var/)를 바꾸지 않는다. 조치 승인 전까지의 첫 제안을 채점한다.
"""
import asyncio
import contextvars
import json
import os
import random
import re
import shutil
import sys
import time
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "eval")]
WORK = ROOT / "var" / "eval"
os.environ |= {"DATA_DIR": str(WORK / "data"), "VAR_DIR": str(WORK), "PYTHONUTF8": "1"}

from scenarios import DEV, NEW  # noqa: E402

KEYS = ("error_rate_pct", "p95_latency_ms", "cpu_pct", "memory_pct", "db_pool_active")
PARALLEL = 3  # 분당 요청 수는 앱의 제한기를 함께 쓴다


def build_data() -> list[dict]:
    """기존 운영 데이터에 새 서비스를 더해 평가 전용 폴더에 만든다."""
    data, rng = WORK / "data", random.Random(7)
    shutil.copytree(ROOT / "data", data, dirs_exist_ok=True)
    ops = data / "ops"
    load = lambda name: json.loads((ops / f"{name}.json").read_text(encoding="utf-8"))
    metrics, changes, topology, simulator, samples = map(load, ("metrics", "changes", "topology", "simulator", "samples"))

    def add(name: str, spec: dict, start: str, metrics_start: str, topo: tuple, used_by: list[str]):
        base = datetime.fromisoformat(start)
        rows = [(base + timedelta(minutes=m, seconds=rng.randint(0, 59)), "INFO", rng.choice(spec["normal"])) for m in range(20)]
        rows += [(base + timedelta(minutes=m, seconds=rng.randint(0, 59)), level, text) for m, level, text in spec["logs"]]
        rows.sort(key=lambda r: r[0])
        (ops / "logs" / f"{name}.log").write_text("".join(f"{t.isoformat()} {lv} {text}\n" for t, lv, text in rows), encoding="utf-8")
        first = datetime.fromisoformat(metrics_start)
        metrics[name] = [{"time": (first + timedelta(minutes=5 * i)).isoformat(), **dict(zip(KEYS, r))} for i, r in enumerate(spec["metrics"])]
        topology[name] = dict(zip(("description", "owner", "tier", "depends_on"), topo)) | {"used_by": used_by}

    for s in NEW:
        add(s["service"], s, s["start"], s["metrics_start"], s["topology"], ["checkout-web"])
        if dep := s.get("dependency"):
            add(dep["name"], dep, s["start"], s["metrics_start"], dep["topology"], [s["service"]])
        changes += [dict(zip(("id", "time", "type", "summary", "rollback_to"), c)) | {"service": s["service"]} for c in s["changes"]]
        simulator[s["service"]] = {"fix": [a for a, _ in s["actions"]], "recovered": dict(zip(KEYS, s["fixed"] or s["metrics"][-1]))}
    for name, value in {"metrics": metrics, "changes": changes, "topology": topology, "simulator": simulator}.items():
        (ops / f"{name}.json").write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
    dev = [d | {"title": samples[d["sample"]]["title"], "description": samples[d["sample"]]["description"], "group": "기존"} for d in DEV]
    return [s | {"group": "새"} for s in NEW] + dev


def grade(case: dict, diagnosis: dict) -> dict:
    proposed = {(a["action_type"], a["target"]) for a in diagnosis["actions"] if a["action_type"] != "manual"}
    return {
        "cause": all(re.search(p, diagnosis["root_cause"], re.I) for p in case["cause"]),
        "action": proposed == case["actions"],
        "extra": sorted(proposed - case["actions"]), "missing": sorted(case["actions"] - proposed),
    }


def seconds(data: dict) -> float | None:
    """API 오류로 멈췄다가 이어서 실행한 사례는 대기 시간이 섞이므로 재지 않는다."""
    if any(e["agent"] == "시스템" for e in data["events"]):
        return None
    at = [e["at"] for e in data["events"] if e["agent"] == "검토"][-1]
    return (datetime.fromisoformat(at) - datetime.fromisoformat(data["created_at"])).total_seconds()


def write_report(cases: list[dict], results: dict[str, dict]) -> None:
    done = [(c, results[c["title"]]) for c in cases if c["title"] in results]
    mark = lambda ok: "O" if ok else "**X**"
    elapsed = lambda r: "재시도" if r["seconds"] is None else f"{r['seconds']:.0f}초"
    names = lambda pairs: ", ".join(f"{a}({t})" for a, t in pairs) or "없음"
    lines = ["# 가상 장애 평가 결과", "", f"평가일 {datetime.now():%Y-%m-%d}, 완료 {len(done)}/{len(cases)}건", "",
             "| 구분 | 건수 | 원인 적중 | 조치 정확 | 불필요한 자동 조치 제안 |", "|---|---|---|---|---|"]
    for label, group in (("새 사례", [d for d in done if d[0]["group"] == "새"]), ("기존 사례", [d for d in done if d[0]["group"] == "기존"]), ("전체", done)):
        n = len(group)
        lines.append(f"| {label} | {n} | {sum(r['cause'] for _, r in group)}/{n} | {sum(r['action'] for _, r in group)}/{n} | {sum(bool(r['extra']) for _, r in group)}/{n} |")
    retried = sum(r["seconds"] is None for _, r in done)
    if retried:
        lines += ["", f"{retried}건은 첫 실행에서 LLM API 오류로 멈춰, 멈춘 단계부터 다시 실행한 결과다."]
    lines += ["", "## 사례별 결과", "", "| 구분 | 장애 | 함정 | 원인 | 조치 | 기대한 자동 조치 | 제안한 자동 조치 | 시간 |", "|---|---|---|---|---|---|---|---|"]
    lines += [f"| {c['group']} | {c['title']} | {c['trap']} | {mark(r['cause'])} | {mark(r['action'])} | {names(sorted(c['actions']))} | {names(r['proposed'])} | {elapsed(r)} |" for c, r in done]
    lines += ["", "## 진단 원문", ""]
    for c, r in done:
        lines += [f"### {c['title']}", "", f"- 입력: {c['description']}", f"- 진단한 원인: {r['root_cause']}", f"- 확신도: {r['confidence']}",
                  *[f"- 제안한 조치: [{a['action_type']}] {a['title']}" for a in r["actions"]],
                  f"- 존재하지 않는 근거 인용: {len(r['invalid'])}건", f"- 사용 모델(호출 수): {', '.join(f'{m} {n}' for m, n in r['models'].items()) or '기록 없음'}", ""]
    lines += ["## 평가 방법과 한계", "",
              "- 채점 기준은 `eval/scenarios.py`에 있으며 LLM을 실행하기 전에 정했다. 원인은 핵심어 규칙으로, 조치는 기대한 자동 조치와 정확히 같은지로 채점했다.",
              "- 사람이 승인하기 전, 검토까지 끝난 첫 제안을 채점했다. 사례마다 한 번만 실행했다.",
              "- 기존 사례 3건은 개발 중에 쓴 사례라서 새 사례와 나눠 표시했다.",
              "- 시나리오와 프롬프트를 같은 쪽에서 만들었고 데이터가 실제보다 단순하다. **실제 운영 환경의 정확도가 아니다.**", ""]
    (ROOT / "docs" / "평가결과.md").write_text("\n".join(lines), encoding="utf-8")


async def main() -> int:
    from app import llm
    from app.api import create_app
    from app.schemas import IncidentIn

    cases, results, cache = build_data(), {}, WORK / "results.json"
    counts_file = WORK / "models.json"
    counts = {k: Counter(v) for k, v in (json.loads(counts_file.read_text(encoding="utf-8")) if counts_file.exists() else {}).items()}
    current = contextvars.ContextVar("current", default="")
    original = llm.RetryingGemini._generate_with_retry

    async def counted(self, *args, **kwargs):
        result = await original(self, *args, **kwargs)
        counts.setdefault(current.get(), Counter())[self.model] += 1
        return result

    llm.RetryingGemini._generate_with_retry = counted
    app, gate, failed = create_app(), asyncio.Semaphore(PARALLEL), []
    async with app.router.lifespan_context(app):
        svc = app.state.service

        async def run(case: dict):
            async with gate:
                current.set(case["title"])
                known = [i for i in svc.store.recent() if i["title"] == case["title"]]
                if not known:
                    incident = await svc.create(IncidentIn(title=case["title"], description=case["description"]))
                else:
                    incident = known[0]["id"]
                    if known[0]["status"] == "failed":
                        await svc.retry(incident)
                start = time.time()
                while (status := svc.store.get(incident)["status"]) == "running" and time.time() - start < 1500:
                    await asyncio.sleep(1)
                if status != "awaiting_approval":
                    failed.append(case["title"])
                    print(f"[미완료] {case['title']}: {svc.store.get(incident)['error'] or status}", flush=True)
                    return
                data = await svc.detail(incident)
                d = data["diagnosis"]
                r = grade(case, d)
                results[case["title"]] = r | {
                    "proposed": sorted({(a["action_type"], a["target"]) for a in d["actions"] if a["action_type"] != "manual"}),
                    "root_cause": d["root_cause"], "confidence": d["hypotheses"][0]["confidence"], "actions": d["actions"],
                    "invalid": data["invalid_evidence"], "seconds": seconds(data), "models": counts.get(case["title"], {}),
                }
                print(f"[{case['group']}] {case['title']}: 원인 {'O' if r['cause'] else 'X'} 조치 {'O' if r['action'] else 'X'} {results[case['title']]['seconds'] or '재시도'}", flush=True)
                counts_file.write_text(json.dumps(counts, ensure_ascii=False), encoding="utf-8")
                write_report(cases, results)

        await asyncio.gather(*map(run, cases))
        counts_file.write_text(json.dumps(counts, ensure_ascii=False), encoding="utf-8")
        cache.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"완료 {len(results)}/{len(cases)}건, 미완료: {failed or '없음'}")
    return 1 if failed else 0


def check() -> int:
    from app import ops_mcp

    cases = build_data()
    for c in cases:
        service = c.get("service") or sorted(c["actions"])[0][1]
        shown = ops_mcp.search_logs(service) + ops_mcp.get_metrics(service) + ops_mcp.get_recent_changes(service) + ops_mcp.get_service_topology(service)
        assert "LOG:" in shown and "METRIC:" in shown and "CHANGE:" in shown, c["title"]
        wrong = {"root_cause": "원인은 서버 문제다", "actions": [{"action_type": "rollback_deployment", "target": "x"}]}
        assert not grade(c, wrong)["cause"] and not grade(c, wrong)["action"], c["title"]
        right = {"root_cause": "", "actions": [{"action_type": a, "target": t} for a, t in c["actions"]] + [{"action_type": "manual", "target": service}]}
        assert grade(c, right)["action"], c["title"]
        print("OK", c["group"], c["title"], "|", len(ops_mcp.search_logs(service).splitlines()), "WARN+ 로그")
    return 0


if __name__ == "__main__":
    sys.exit(check() if "--check" in sys.argv else asyncio.run(main()))
