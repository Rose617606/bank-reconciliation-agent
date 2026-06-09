"""PostToolUse Hook — 文件写入后自动检查"""
import sys
import json
import subprocess
import os
from pathlib import Path

def main():
    try:
        data = json.loads(sys.stdin.read())
        file_path = data.get("tool_input", {}).get("file_path", "")
    except (json.JSONDecodeError, KeyError):
        sys.exit(0)

    if not file_path or not os.path.exists(file_path):
        sys.exit(0)

    # 仅处理 Python 文件
    if not file_path.endswith(".py"):
        sys.exit(0)

    project_root = Path(file_path).parent
    while project_root != project_root.parent:
        if (project_root / ".venv").exists():
            break
        project_root = project_root.parent

    python_exe = project_root / ".venv" / "Scripts" / "python"
    if not python_exe.exists():
        sys.exit(0)

    # 尝试 ruff 检查
    try:
        result = subprocess.run(
            [str(python_exe), "-m", "ruff", "check", file_path, "--select=E,F"],
            capture_output=True, text=True, timeout=30
        )
        if result.returncode != 0:
            print(json.dumps({
                "decision": "block",
                "reason": f"⚠️ Lint 检查发现问题:\n{result.stdout.strip()}"
            }))
            sys.exit(0)
    except (subprocess.TimeoutExpired, FileNotFoundError):
        pass  # ruff 未安装则不拦截

    sys.exit(0)

if __name__ == "__main__":
    main()
