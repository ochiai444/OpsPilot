"""화면만 실행해도 동작하도록, 분석 서버(API)가 꺼져 있으면 함께 켠다."""
import atexit
import os
import socket
import subprocess
import sys
from pathlib import Path

import httpx
import streamlit as st

ROOT = Path(__file__).resolve().parent.parent


def healthy(url: str) -> dict | None:
    try:
        data = httpx.get(url + "/health", timeout=3).json()
        return data if isinstance(data, dict) and "mcp_tools" in data else None
    except (httpx.HTTPError, ValueError):
        return None


@st.cache_resource(show_spinner=False)
def start_local_api() -> tuple[str, subprocess.Popen]:
    """빈 포트에 API를 켠다. 모든 접속자가 서버 하나를 함께 쓴다."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    (ROOT / "var").mkdir(exist_ok=True)
    with open(ROOT / "var" / "api.log", "w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.api:app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT, env={**os.environ, "PYTHONUTF8": "1"}, stdout=log, stderr=subprocess.STDOUT,
        )
    atexit.register(process.terminate)
    return f"http://127.0.0.1:{port}", process
