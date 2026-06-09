"""PreToolUse Hook — 拦截危险的 Bash 命令"""
import sys
import json
import os

DANGEROUS_PATTERNS = [
    "rm -rf /",
    "rm -rf ~",
    "rm -rf .",
    "git push --force",
    "git push -f",
    "DROP TABLE",
    "DROP DATABASE",
    "TRUNCATE TABLE",
    "chmod 777",
    "> /dev/sda",
    "mkfs.",
    "dd if=",
    ":(){ :|:& };:",  # fork bomb
]

def main():
    try:
        data = json.loads(sys.stdin.read())
        command = data.get("tool_input", {}).get("command", "")
    except (json.JSONDecodeError, KeyError):
        sys.exit(0)  # 解析失败不拦截，让 Claude 处理

    for pattern in DANGEROUS_PATTERNS:
        if pattern.lower() in command.lower():
            print(json.dumps({
                "decision": "block",
                "reason": f"🚫 高危命令被拦截: 匹配到危险模式 '{pattern}'。请确认操作意图。"
            }))
            sys.exit(0)

    sys.exit(0)  # 放行

if __name__ == "__main__":
    main()
