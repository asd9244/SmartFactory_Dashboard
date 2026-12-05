"""Claude가 파일을 고친 직후 관련 테스트만 돌리는 hook.

- Dashboard/<패키지>/ 안의 .py 파일 -> 그 패키지의 테스트
- Dashboard/config/ 안의 설정 파일 -> 모든 패키지의 테스트 (설정은 전부가 읽는다)
- 그 밖의 파일 -> 아무것도 안 함
테스트가 실패하면 결과를 Claude에게 돌려줘서(종료 코드 2) 바로 고치게 한다.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

PACKAGES = ("simulator", "collector", "backend")

root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2])
dashboard = root / "Dashboard"

data = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
file_path = (data.get("tool_input") or {}).get("file_path") or ""
if not file_path:
    sys.exit(0)

rel = os.path.relpath(os.path.normcase(os.path.abspath(file_path)), os.path.normcase(dashboard))
parts = Path(rel).parts
if not parts or parts[0] == "..":
    sys.exit(0)

if parts[0] in PACKAGES and file_path.endswith(".py"):
    targets = [parts[0]]
elif parts[0] == "config":
    targets = list(PACKAGES)
else:
    sys.exit(0)

cmd = ["uv", "run", "pytest", "-q", *[f"{p}/tests" for p in targets]]
try:
    result = subprocess.run(
        cmd, cwd=dashboard, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=150,
    )
except subprocess.TimeoutExpired:
    print(f"테스트 시간 초과: {' '.join(cmd)}", file=sys.stderr)
    sys.exit(2)

if result.returncode == 0:
    last = (result.stdout.strip().splitlines() or [""])[-1]
    print(f"테스트 통과 ({', '.join(targets)}): {last}")
    sys.exit(0)

output = (result.stdout + result.stderr).strip().splitlines()
print(f"테스트 실패 ({', '.join(targets)}). 원인을 확인하고 고칠 것.", file=sys.stderr)
print("\n".join(output[-60:]), file=sys.stderr)
sys.exit(2)
