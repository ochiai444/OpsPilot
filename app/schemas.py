from typing import Literal

from pydantic import BaseModel, Field

ActionType = Literal[
    "rollback_deployment", "restart_service", "scale_out", "disable_feature_flag", "renew_certificate", "manual"
]


class Triage(BaseModel):
    symptoms: list[str] = Field(description="입력에서 확인되는 증상만. 추측은 쓰지 않는다")
    affected_services: list[str] = Field(description="영향을 받는 서비스의 정확한 이름. 등록 서비스 목록의 이름을 우선 사용")
    category: Literal["database", "resource", "network", "certificate", "deployment", "external_dependency", "unknown"]
    severity_reason: str = Field(description="등급 기준에 비춘 판단 근거 한두 문장")
    severity: Literal["SEV1", "SEV2", "SEV3", "SEV4"]
    search_queries: list[str] = Field(description="런북과 과거 장애를 찾을 검색어 2~4개")


class Hypothesis(BaseModel):
    title: str
    reasoning: str = Field(description="근거에서 결론까지의 논리")
    counter_evidence: str = Field(description="이 가설에 맞지 않는 사실. 없으면 '없음'")
    evidence_ids: list[str] = Field(description="근거 ID. 예: LOG:payment-api:0031")
    confidence: Literal["high", "medium", "low"]


class Action(BaseModel):
    title: str
    action_type: ActionType = Field(description="자동 실행할 수 없는 작업은 manual")
    target: str = Field(description="대상 서비스의 정확한 이름")
    detail: str = Field(description="롤백 버전, 플래그 이름, 수동 절차 등 실행에 필요한 내용")
    rationale: str
    risk: Literal["high", "medium", "low"]
    rollback_plan: str = Field(description="조치가 잘못됐을 때 되돌리는 방법")
    evidence_ids: list[str]


class Diagnosis(BaseModel):
    hypotheses: list[Hypothesis] = Field(description="가능성이 높은 순서로 2~3개")
    root_cause: str = Field(description="가장 유력한 근본 원인. 확정할 수 없으면 그렇게 쓴다")
    customer_impact: str
    actions: list[Action] = Field(description="실행할 순서대로. 즉시 완화 조치를 먼저 둔다")
    open_questions: list[str] = Field(description="사람이 추가로 확인해야 하는 사항")


class Review(BaseModel):
    checks: list[str] = Field(description="항목별 점검 결과")
    issues: list[str] = Field(description="반드시 고쳐야 하는 문제. 없으면 빈 목록")
    verdict: Literal["approve", "revise"]


class IncidentIn(BaseModel):
    title: str = Field(min_length=2, max_length=120)
    description: str = Field(min_length=5, max_length=5000)
    logs: str = Field(default="", max_length=60000)


class DecisionIn(BaseModel):
    decision: Literal["approve", "reject", "rediagnose"]
    action_ids: list[str] = []
    approver: str = Field(min_length=1, max_length=50)
    comment: str = Field(default="", max_length=2000)


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
