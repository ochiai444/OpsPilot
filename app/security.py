"""LLM에 보내기 전에 개인정보와 비밀값을 가린다."""
import re

_RULES = [
    ("개인키", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S)),
    ("JWT", re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+")),
    ("토큰", re.compile(r"(?i)\bbearer\s+[\w.~+/=-]{8,}")),
    ("API키", re.compile(r"\b(?:sk|pk|ghp|xox[abp]|AKIA)[-_]?[A-Za-z0-9_-]{12,}")),
    ("비밀값", re.compile(r"(?i)\b(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token)\b[\"']?\s*[:=]\s*[\"']?[^\s\"',;]+")),
    ("이메일", re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    ("주민번호", re.compile(r"(?<!\d)\d{6}-[1-8]\d{6}(?!\d)")),
    ("카드번호", re.compile(r"(?<!\d)\d{4}[- ]\d{4}[- ]\d{4}[- ]\d{4}(?!\d)")),
    ("전화번호", re.compile(r"(?<!\d)01[016789][- ]?\d{3,4}[- ]?\d{4}(?!\d)")),
]


def mask(text: str) -> tuple[str, int]:
    """(마스킹된 텍스트, 마스킹 건수)를 반환한다."""
    total = 0
    for label, pattern in _RULES:
        text, count = pattern.subn(f"[{label} 가림]", text)
        total += count
    return text, total
