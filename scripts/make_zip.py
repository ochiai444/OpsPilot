"""제출용 ZIP을 만든다: python scripts/make_zip.py [출력 경로]

가상환경, 실행 데이터, API 키가 든 .env는 넣지 않는다.
"""
import os
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "OpsPilot.zip"
SKIP_DIRS = {".git", ".venv", "var", "__pycache__", ".pytest_cache"}


def secrets() -> list[bytes]:
    env = ROOT / ".env"
    lines = env.read_text(encoding="utf-8").splitlines() if env.exists() else []
    pairs = [line.split("=", 1) for line in lines if "=" in line and not line.startswith("#")]
    return [value.strip().strip("\"'").encode() for key, value in pairs if key.strip().endswith("_KEY") and value.strip()]


def main() -> None:
    files = []
    for folder, dirs, names in os.walk(ROOT):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        files += [Path(folder) / n for n in sorted(names) if n != ".env" and not n.endswith((".zip", ".pyc", "데모영상.mp4"))]  # 같은 영상이 docs/demo.mp4에 있다
    keys = secrets()
    for path in files:
        if any(key in path.read_bytes() for key in keys):
            sys.exit(f"API 키가 들어 있어 중단했습니다: {path.relative_to(ROOT)}")
    with zipfile.ZipFile(OUTPUT, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            archive.write(path, "OpsPilot/" + path.relative_to(ROOT).as_posix())
    print(f"{OUTPUT.name}: 파일 {len(files)}개, {OUTPUT.stat().st_size // 1024}KB")


if __name__ == "__main__":
    main()
