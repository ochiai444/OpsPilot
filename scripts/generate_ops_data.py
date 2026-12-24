"""시뮬레이션 운영 환경 데이터(로그·메트릭·변경 이력)를 생성한다.

실제 시스템 데이터가 아닌 가상 데이터이며, 시드가 고정되어 항상 같은 결과가 나온다.
실행: python scripts/generate_ops_data.py
"""
import json
import random
from datetime import datetime, timedelta
from pathlib import Path

OPS = Path(__file__).resolve().parent.parent / "data" / "ops"
rng = random.Random(42)


def write_log(service: str, start: str, normal: list[str], incident: list[tuple[int, str, str]], minutes: int):
    """normal은 전 구간에 섞이는 정상 로그, incident는 (경과분, 레벨, 메시지) 목록."""
    base = datetime.fromisoformat(start)
    rows = [(base + timedelta(minutes=m, seconds=rng.randint(0, 59)), "INFO", rng.choice(normal)) for m in range(minutes)]
    rows += [(base + timedelta(minutes=m, seconds=rng.randint(0, 59)), level, msg) for m, level, msg in incident]
    rows.sort(key=lambda r: r[0])
    text = "\n".join(f"{t.isoformat()} {level} {msg}" for t, level, msg in rows)
    (OPS / "logs" / f"{service}.log").write_text(text + "\n", encoding="utf-8")


def series(start: str, step: int, rows: list[tuple]):
    base = datetime.fromisoformat(start)
    keys = ("error_rate_pct", "p95_latency_ms", "cpu_pct", "memory_pct", "db_pool_active")
    return [{"time": (base + timedelta(minutes=i * step)).isoformat(), **dict(zip(keys, r))} for i, r in enumerate(rows)]


# 시나리오 1: 배포로 유입된 커넥션 누수
write_log(
    "payment-api", "2026-12-19T13:40:00",
    ["POST /v1/payments 200 142ms", "GET /v1/payments/{id} 200 31ms", "HikariPool-1 stats (active=11, idle=39, waiting=0)"],
    [
        (15, "INFO", "Application started version=v2.14.0 commit=9f3ac21"),
        (20, "WARN", "HikariPool-1 stats (active=27, idle=23, waiting=0)"),
        (25, "WARN", "ProxyLeakTask - Connection leak detection triggered for conn48 at RefundReconcileService.reconcile(RefundReconcileService.java:88)"),
        (27, "WARN", "HikariPool-1 stats (active=44, idle=6, waiting=2)"),
        (29, "WARN", "ProxyLeakTask - Connection leak detection triggered for conn61 at RefundReconcileService.reconcile(RefundReconcileService.java:88)"),
        (31, "ERROR", "HikariPool-1 - Connection is not available, request timed out after 30000ms (total=50, active=50, idle=0, waiting=83)"),
        (31, "ERROR", "POST /v1/payments 500 30012ms SQLTransientConnectionException"),
        (32, "ERROR", "HikariPool-1 - Connection is not available, request timed out after 30000ms (total=50, active=50, idle=0, waiting=121)"),
        (33, "ERROR", "POST /v1/payments 500 30007ms SQLTransientConnectionException"),
        (34, "WARN", "Readiness probe failed: /health/ready 503 (db pool exhausted)"),
        (36, "ERROR", "POST /v1/payments 500 30021ms SQLTransientConnectionException"),
        (38, "ERROR", "HikariPool-1 - Connection is not available, request timed out after 30000ms (total=50, active=50, idle=0, waiting=164)"),
    ], 42)

# 시나리오 2: 기능 플래그로 켜진 무제한 캐시 → OOM
write_log(
    "order-service", "2026-12-20T18:50:00",
    ["GET /orders 200 48ms", "POST /orders 201 97ms", "Consumed order-events partition=3 lag=12"],
    [
        (10, "INFO", "FeatureFlag changed key=recommendation-cache-v2 value=true"),
        (18, "WARN", "RecommendationCache size=412000 entries, eviction=none"),
        (24, "WARN", "GC overhead: Pause Full (Ergonomics) 1840ms heap 3.4G->3.3G(4.0G)"),
        (28, "WARN", "RecommendationCache size=981000 entries, eviction=none"),
        (31, "WARN", "GC overhead: Pause Full (Ergonomics) 4210ms heap 3.9G->3.9G(4.0G)"),
        (33, "ERROR", "java.lang.OutOfMemoryError: Java heap space at RecommendationCache.put(RecommendationCache.java:57)"),
        (34, "ERROR", "Container order-service-7d9f terminated reason=OOMKilled exitCode=137"),
        (36, "INFO", "Application started version=v5.8.2 commit=11be0d7"),
        (43, "WARN", "RecommendationCache size=733000 entries, eviction=none"),
        (47, "ERROR", "java.lang.OutOfMemoryError: Java heap space at RecommendationCache.put(RecommendationCache.java:57)"),
        (48, "ERROR", "Container order-service-7d9f terminated reason=OOMKilled exitCode=137 restartCount=2"),
    ], 52)

# 시나리오 3: 인증서 만료. 직전 배포는 원인이 아닌 교란 요인이다.
write_log(
    "auth-gateway", "2026-12-21T08:30:00",
    ["POST /oauth/token 200 63ms", "GET /oauth/jwks 200 4ms", "session cache hit ratio=0.97"],
    [
        (8, "INFO", "Application started version=v3.2.1 commit=77ad901"),
        (12, "INFO", "Smoke test passed: 42/42 (v3.2.1)"),
        (25, "WARN", "mTLS client certificate CN=auth-gateway.internal expires in 5 minutes (notAfter=2026-12-21T09:00:00)"),
        (30, "ERROR", "TLS handshake failed peer=idp-connector:8443 alert=certificate_expired notAfter=2026-12-21T09:00:00"),
        (31, "ERROR", "POST /oauth/token 502 upstream idp-connector unavailable"),
        (33, "ERROR", "TLS handshake failed peer=idp-connector:8443 alert=certificate_expired notAfter=2026-12-21T09:00:00"),
        (35, "ERROR", "cert-renewer job last success=2026-09-22 status=FAILED reason='ACME DNS challenge permission denied'"),
        (37, "ERROR", "POST /oauth/token 502 upstream idp-connector unavailable"),
        (39, "WARN", "Existing sessions unaffected; new login success ratio=0.03"),
    ], 42)

for name, lines in {
    "payment-db": ["checkpoint complete: wrote 812 buffers", "connections: 61/500 cpu=22%"],
    "inventory-service": ["GET /stock/{sku} 200 12ms", "stock sync completed items=1840"],
    "idp-connector": ["LDAP bind ok 8ms", "health check ok"],
}.items():
    write_log(name, "2026-12-21T08:30:00", lines, [], 30)

healthy = lambda start: series(start, 5, [(0.1, 40, 22, 45, 0)] * 4)
metrics = {
    "payment-api": series("2026-12-19T13:50:00", 5, [
        (0.2, 180, 34, 52, 11), (0.2, 190, 35, 53, 14), (0.4, 420, 37, 55, 27), (1.9, 2600, 38, 56, 42),
        (38.5, 30000, 29, 57, 50), (61.2, 30000, 24, 57, 50)]),
    "order-service": series("2026-12-20T18:55:00", 8, [
        (0.1, 95, 41, 48, 9), (0.1, 110, 44, 58, 9), (0.3, 340, 63, 79, 10), (2.7, 2900, 92, 97, 11),
        (47.0, 8200, 97, 99, 8), (22.4, 5100, 90, 93, 9)]),
    "auth-gateway": series("2026-12-21T08:40:00", 5, [
        (0.1, 70, 18, 39, 0), (0.1, 72, 18, 39, 0), (0.1, 70, 19, 39, 0), (0.2, 74, 18, 39, 0),
        (96.8, 210, 12, 39, 0), (97.1, 205, 12, 39, 0)]),
    "payment-db": healthy("2026-12-19T14:00:00"),
    "inventory-service": healthy("2026-12-20T19:20:00"),
    "idp-connector": healthy("2026-12-21T08:55:00"),
}
changes = [
    {"id": "CHG-3101", "service": "payment-api", "time": "2026-12-19T13:55:00", "type": "deployment", "summary": "v2.13.4 → v2.14.0: 환불 대사(RefundReconcileService) 배치 추가", "rollback_to": "v2.13.4"},
    {"id": "CHG-3077", "service": "payment-api", "time": "2026-12-12T10:10:00", "type": "deployment", "summary": "v2.13.3 → v2.13.4: 로그 포맷 변경", "rollback_to": "v2.13.3"},
    {"id": "CHG-3120", "service": "order-service", "time": "2026-12-20T19:00:00", "type": "feature_flag", "summary": "recommendation-cache-v2: OFF → ON (트래픽 100%)", "rollback_to": "OFF"},
    {"id": "CHG-3098", "service": "order-service", "time": "2026-12-18T11:00:00", "type": "deployment", "summary": "v5.8.1 → v5.8.2: 주문 상세 화면 문구 수정", "rollback_to": "v5.8.1"},
    {"id": "CHG-3131", "service": "auth-gateway", "time": "2026-12-21T08:38:00", "type": "deployment", "summary": "v3.2.0 → v3.2.1: 로그인 안내 문구 수정 (스모크 테스트 통과)", "rollback_to": "v3.2.0"},
    {"id": "CHG-2954", "service": "auth-gateway", "time": "2026-11-28T15:00:00", "type": "config", "summary": "DNS 관리 권한 정비: cert-renewer 서비스 계정 권한 축소", "rollback_to": "이전 IAM 정책"},
]
topology = {
    "payment-api": {"description": "결제 승인·취소 API", "owner": "결제플랫폼팀", "tier": 1, "depends_on": ["payment-db"], "used_by": ["checkout-web"]},
    "order-service": {"description": "주문 생성·조회", "owner": "주문플랫폼팀", "tier": 1, "depends_on": ["inventory-service"], "used_by": ["checkout-web"]},
    "auth-gateway": {"description": "로그인·토큰 발급 게이트웨이", "owner": "인증플랫폼팀", "tier": 1, "depends_on": ["idp-connector"], "used_by": ["checkout-web", "admin-web"]},
    "payment-db": {"description": "결제 DB(PostgreSQL)", "owner": "DBA팀", "tier": 1, "depends_on": [], "used_by": ["payment-api"]},
    "inventory-service": {"description": "재고 조회", "owner": "주문플랫폼팀", "tier": 2, "depends_on": [], "used_by": ["order-service"]},
    "idp-connector": {"description": "사내 계정 저장소 연동", "owner": "인증플랫폼팀", "tier": 1, "depends_on": [], "used_by": ["auth-gateway"]},
}
# 시뮬레이터 전용 정답. MCP 조회 도구로는 절대 노출하지 않는다.
simulator = {
    "payment-api": {"fix": ["rollback_deployment"], "recovered": {"error_rate_pct": 0.2, "p95_latency_ms": 185, "cpu_pct": 34, "memory_pct": 52, "db_pool_active": 12}},
    "order-service": {"fix": ["disable_feature_flag"], "recovered": {"error_rate_pct": 0.1, "p95_latency_ms": 98, "cpu_pct": 42, "memory_pct": 49, "db_pool_active": 9}},
    "auth-gateway": {"fix": ["renew_certificate"], "recovered": {"error_rate_pct": 0.1, "p95_latency_ms": 71, "cpu_pct": 18, "memory_pct": 39, "db_pool_active": 0}},
}
samples = [
    {"title": "결제 승인 API 5xx 급증", "description": "14:11부터 payment-api 결제 승인 요청의 절반 이상이 500으로 실패합니다. 응답이 30초씩 걸리다가 실패하고, 고객센터에 결제 실패 문의가 들어오고 있습니다."},
    {"title": "주문 서비스 파드 반복 재시작", "description": "19:20경부터 order-service 파드가 계속 재시작되고 주문 조회가 느립니다. 오늘 저녁 프로모션 트래픽 때문인지 확인이 필요합니다."},
    {"title": "신규 로그인 전면 실패", "description": "09:00부터 auth-gateway에서 새로 로그인하는 사용자가 모두 실패합니다. 08:38에 배포가 있었는데 롤백해야 할까요? 이미 로그인한 사용자는 정상입니다."},
]
for name, obj in {"metrics": metrics, "changes": changes, "topology": topology, "simulator": simulator, "samples": samples}.items():
    (OPS / f"{name}.json").write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
print("generated:", OPS)
