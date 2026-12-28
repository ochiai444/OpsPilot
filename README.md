# OpsPilot

증상을 입력하면 여러 Agent가 로그와 과거 장애를 조사해 원인과 조치를 제안하고, 승인된 조치만 실행한 뒤 보고서를 작성하는 장애 대응 서비스입니다. 운영 데이터와 조치 실행은 시뮬레이션입니다.

[![데모 영상 보기](docs/images/demo-preview.png)](docs/demo.mp4)

이미지를 누르면 데모 영상(1분 26초)을 볼 수 있습니다. 2026-12-24에 Gemini로 실제 분석한 결과를 새 화면에서 다시 재생해 녹화했습니다.

![Multi-Agent 구성도](docs/images/multi-agent.png)

실제 LLM으로 예시 3건을 처리한 기록은 [docs/실행결과.md](docs/실행결과.md)에 있습니다. 가상 장애 10건으로 평가한 결과는 [docs/평가결과.md](docs/평가결과.md)에 있으며, `python eval/run_eval.py`로 다시 실행할 수 있습니다.

![진단 화면](docs/images/screen-diagnosis.png)

## 실행

Python 3.12 또는 3.13이 필요합니다.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
cp .env.example .env             # API 키 입력
python run.py
```

`.env`에 다음 중 하나를 입력합니다.

- **무료**: [Google AI Studio](https://aistudio.google.com/apikey)에서 발급한 키를 `GEMINI_API_KEY`에 입력합니다(만 18세 이상). 무료 등급에 보낸 내용은 Google 제품 개선에 쓰일 수 있으므로 가상 데이터만 넣으세요.
- **Claude**: `ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart`. API 크레딧이 필요합니다.

두 키를 모두 입력하면 Claude를 사용합니다. 바꾸려면 `LLM_PROVIDER`를 지정하고 서버를 다시 시작하세요.

실행하면 화면 주소가 출력됩니다(기본값 http://localhost:8501). 기본 포트가 사용 중이면 다음 빈 포트를 씁니다. 처음에는 임베딩 모델(약 220MB)을 내려받습니다.

Docker를 쓰려면 `.env`에 API 키를 입력한 뒤 `docker compose up --build`를 실행하세요.

## 테스트

```bash
python -m pytest -q
```

LLM 응답만 대체하고 MCP 서버, LangGraph, SQLite, API는 실제로 실행하므로 API 비용이 들지 않습니다. 진단 품질은 실제 LLM으로 확인해야 합니다. 서버를 켠 상태에서 다음 명령을 실행하면 예시 3건을 처리하고 `docs/실행결과.md`에 저장합니다. API 포트가 8000이 아니면 주소를 인자로 넘기세요.

```bash
python scripts/run_demo.py http://127.0.0.1:8001
```

## 구조

| 경로 | 역할 |
|---|---|
| `app/graph.py` | LangGraph Multi-Agent 워크플로 |
| `app/prompts.py` | 역할별 프롬프트 |
| `app/llm.py` | LLM 호출(Gemini·Claude), 구조화 출력, ReAct, 오류 처리 |
| `app/rag.py` | 문서 분할, FAISS + BM25 검색 |
| `app/ops_mcp.py` | 운영 시스템 MCP 서버(시뮬레이션) |
| `app/service.py`, `app/api.py` | 실행·승인·대화 관리, FastAPI |
| `ui/streamlit_app.py` | 화면. 이 파일만 실행해도 분석 서버가 함께 켜진다 |
| `data/` | 가상 운영 데이터와 지식 문서 |
| `var/` | 실행 중 생성되는 DB와 캐시(삭제하면 초기화) |

Claude를 쓸 때의 기본 모델 `claude-opus-5-6`은 30일 데이터 보존이 필요하므로, 데이터 무보존(ZDR) 계약 조직에서는 `.env`의 `LLM_MODEL`을 `claude-opus-5-5`로 바꾸세요.
