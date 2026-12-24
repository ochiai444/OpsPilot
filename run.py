"""API와 UI를 함께 실행한다: python run.py"""
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent
HOST = os.environ.get("HOST", "127.0.0.1")


def free_port(preferred: int) -> str:
    """원하는 포트를 다른 프로그램이 쓰고 있으면 다음 빈 포트를 고른다."""
    for port in range(preferred, preferred + 50):
        with socket.socket() as probe:
            probe.settimeout(0.3)
            if probe.connect_ex(("127.0.0.1", port)) != 0:
                return str(port)
    raise RuntimeError(f"{preferred}번 이후로 사용할 수 있는 포트가 없습니다")


def main() -> int:
    api_port = free_port(int(os.environ.get("API_PORT", "8000")))
    ui_port = free_port(int(os.environ.get("UI_PORT", "8501")))
    env = {**os.environ, "PYTHONUTF8": "1", "API_URL": f"http://127.0.0.1:{api_port}"}
    api = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.api:app", "--host", "127.0.0.1", "--port", api_port], cwd=ROOT, env=env)
    ui = None
    try:
        print("API를 준비하고 있습니다. 처음 실행하면 임베딩 모델을 내려받느라 몇 분 걸릴 수 있습니다.", flush=True)
        while True:
            if api.poll() is not None:
                print("API를 시작하지 못했습니다. 위의 오류를 확인하세요.")
                return 1
            try:
                if httpx.get(f"http://127.0.0.1:{api_port}/health", timeout=2).is_success:
                    break
            except httpx.HTTPError:
                time.sleep(1)
        print(f"화면: http://localhost:{ui_port}  API 문서: http://localhost:{api_port}/docs", flush=True)
        ui = subprocess.Popen([sys.executable, "-m", "streamlit", "run", "ui/streamlit_app.py", "--server.address", HOST,
                               "--server.port", ui_port, "--server.headless", "true"], cwd=ROOT, env=env)
        while api.poll() is None and ui.poll() is None:
            time.sleep(1)
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        for process in (ui, api):
            if process and process.poll() is None:
                process.terminate()


if __name__ == "__main__":
    sys.exit(main())
