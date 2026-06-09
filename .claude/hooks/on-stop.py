"""Stop Hook — 会话结束时的清理和提醒"""
import sys
import json
import os
from pathlib import Path
from datetime import datetime

def main():
    project_root = Path(__file__).parent.parent

    # 记录会话结束时间
    session_log = project_root / ".claude" / "session-log.jsonl"
    entry = {
        "timestamp": datetime.now().isoformat(),
        "project": "bank-reconciliation-agent"
    }
    try:
        with open(session_log, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass

    # 输出摘要提示
    print(json.dumps({
        "message": "✅ 会话已结束。如有未提交的更改，下次会话启动时会提醒。"
    }, ensure_ascii=False))

if __name__ == "__main__":
    main()
