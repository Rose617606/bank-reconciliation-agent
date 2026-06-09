"""SessionStart Hook — 会话启动时注入项目上下文"""
import sys
import json
import os
from pathlib import Path

def main():
    project_root = Path(__file__).parent.parent

    # 读取 git 状态摘要
    try:
        import subprocess
        git_status = subprocess.run(
            ["git", "status", "--short"],
            capture_output=True, text=True, cwd=str(project_root), timeout=10
        )
        dirty_files = [l.strip() for l in git_status.stdout.splitlines() if l.strip()]
    except Exception:
        dirty_files = []

    # 读取最近提交
    try:
        git_log = subprocess.run(
            ["git", "log", "--oneline", "-5"],
            capture_output=True, text=True, cwd=str(project_root), timeout=10
        )
        recent_commits = [l.strip() for l in git_log.stdout.splitlines() if l.strip()]
    except Exception:
        recent_commits = []

    context = {
        "project": "bank-reconciliation-agent",
        "git_status": {
            "dirty_files": dirty_files,
            "recent_commits": recent_commits
        },
        "venv_exists": (project_root / ".venv").exists()
    }

    # 输出上下文注入信息（Claude Code 会读取 stdout）
    print(json.dumps(context, ensure_ascii=False))

if __name__ == "__main__":
    main()
