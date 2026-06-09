"""
开发日志 Hook — 自动记录 Claude Code 的每次文件变更和关键操作

通过 PostToolUse 事件捕获：
- Write/Edit → 记录文件变更
- Bash(git commit) → 记录提交
- Bash(pytest) → 记录测试运行

输出两份日志：
- .claude/dev-log.jsonl  — 结构化数据，可程序化分析
- docs/dev-log.md         — 人类可读的 Markdown 开发日志
"""
import sys
import json
import os
from pathlib import Path
from datetime import datetime, timezone, timedelta

# 北京时间
TZ = timezone(timedelta(hours=8))

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
JSONL_LOG = PROJECT_ROOT / ".claude" / "dev-log.jsonl"
MD_LOG = PROJECT_ROOT / "docs" / "dev-log.md"


def now() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")


def relative(path: str) -> str:
    """转为项目相对路径"""
    try:
        return str(Path(path).relative_to(PROJECT_ROOT))
    except ValueError:
        return path


def append_jsonl(entry: dict):
    JSONL_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(JSONL_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def append_md(line: str):
    """追加一行到 Markdown 日志"""
    MD_LOG.parent.mkdir(parents=True, exist_ok=True)
    # 如果文件不存在，写入表头
    if not MD_LOG.exists():
        with open(MD_LOG, "w", encoding="utf-8") as f:
            f.write("# 开发日志\n\n")
            f.write(f"> 自动生成于 {now()}，由 Claude Code Hooks 驱动\n\n")
            f.write("| 时间 | 操作 | 文件 | 摘要 |\n")
            f.write("|------|------|------|------|\n")
    with open(MD_LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def handle_write(data: dict):
    """处理 Write 工具调用"""
    file_path = data.get("tool_input", {}).get("file_path", "")
    if not file_path:
        return

    rel = relative(file_path)

    # 跳过 .claude 内部文件和日志自身
    if rel.startswith(".claude/") or file_path.endswith("dev-log.jsonl"):
        return

    entry = {
        "timestamp": now(),
        "tool": "Write",
        "file": rel,
        "action": "创建/覆写文件",
    }
    append_jsonl(entry)
    append_md(f"| {now()} | ✏️ 写入 | `{rel}` | 创建/覆写 |")


def handle_edit(data: dict):
    """处理 Edit 工具调用"""
    file_path = data.get("tool_input", {}).get("file_path", "")
    if not file_path:
        return

    rel = relative(file_path)
    if rel.startswith(".claude/"):
        return

    # 提取变更摘要：old_string 的前 80 字符
    old = data.get("tool_input", {}).get("old_string", "")
    new = data.get("tool_input", {}).get("new_string", "")
    summary = ""
    if old and new:
        old_first_line = old.strip().split("\n")[0][:60]
        summary = f"替换: `{old_first_line}...`"

    entry = {
        "timestamp": now(),
        "tool": "Edit",
        "file": rel,
        "action": "编辑文件",
        "summary": summary,
    }
    append_jsonl(entry)
    summary_md = f"<br>{summary}" if summary else ""
    append_md(f"| {now()} | 📝 编辑 | `{rel}` | 修改{summary_md} |")


def handle_bash(data: dict):
    """处理 Bash 工具调用 — 仅记录关键命令"""
    command = data.get("tool_input", {}).get("command", "")
    if not command:
        return

    # 判断命令类型
    if command.startswith("git commit"):
        # 提取 commit message 第一行
        msg = command.replace("git commit", "").strip().strip('"').strip("'")
        msg_first_line = msg.split("\n")[0][:80]
        entry = {
            "timestamp": now(),
            "tool": "Bash",
            "action": "git commit",
            "command": msg_first_line,
        }
        append_jsonl(entry)
        append_md(f"| {now()} | 🔖 提交 | — | {msg_first_line} |")

    elif "pytest" in command:
        entry = {
            "timestamp": now(),
            "tool": "Bash",
            "action": "run tests",
            "command": command[:200],
        }
        append_jsonl(entry)
        append_md(f"| {now()} | 🧪 测试 | — | 运行测试 |")

    elif "pip install" in command or "pip uninstall" in command:
        pkg = command.split("pip install")[-1].strip() if "install" in command else command.split("pip uninstall")[-1].strip()
        entry = {
            "timestamp": now(),
            "tool": "Bash",
            "action": "pip",
            "command": command[:200],
        }
        append_jsonl(entry)
        append_md(f"| {now()} | 📦 依赖 | — | pip: `{pkg[:60]}` |")

    elif command.startswith("mkdir"):
        entry = {
            "timestamp": now(),
            "tool": "Bash",
            "action": "mkdir",
            "command": command[:200],
        }
        append_jsonl(entry)
        append_md(f"| {now()} | 📁 目录 | — | {command[:80]} |")


def handle_session_start(data: dict):
    """会话开始时记录"""
    entry = {
        "timestamp": now(),
        "action": "session_start",
        "session_id": data.get("session_id", "unknown"),
    }
    append_jsonl(entry)
    append_md(f"| {now()} | 🚀 会话开始 | — | Session: {data.get('session_id', 'unknown')[:12]} |")


def handle_session_stop(data: dict):
    """会话停止时记录"""
    entry = {
        "timestamp": now(),
        "action": "session_stop",
    }
    append_jsonl(entry)
    append_md(f"| {now()} | 🏁 会话结束 | — | — |")


def main():
    try:
        data = json.loads(sys.stdin.read())
    except (json.JSONDecodeError, EOFError):
        sys.exit(0)

    hook_event = data.get("hook_event_name", "")
    tool_name = data.get("tool_name", "")

    # 根据事件类型和工具名分发
    if hook_event == "SessionStart":
        handle_session_start(data)
    elif hook_event == "Stop":
        handle_session_stop(data)
    elif hook_event == "PostToolUse":
        if tool_name == "Write":
            handle_write(data)
        elif tool_name == "Edit":
            handle_edit(data)
        elif tool_name == "Bash":
            handle_bash(data)

    sys.exit(0)


if __name__ == "__main__":
    main()
