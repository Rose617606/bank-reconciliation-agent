---
name: commit
description: 标准化提交流程 — 中文约定式提交 + 自动验证 + 生成 commit message
allowed-tools: Read, Bash(git *), Bash(pytest *), Grep
---

# 标准化提交 SOP

## 步骤

### 1. 自动验证
提交前必须运行：
```bash
pytest tests/ -v --tb=short
```

如果测试失败 → 修复后再提交，不允许在失败状态下提交。

### 2. 检查变更范围
```bash
git status
git diff --stat
```
确认变更文件全部相关，无不相关的调试代码混入。

### 3. 生成 Commit Message

格式：`<type>: <简短中文描述>`

| type | 用途 | 示例 |
|------|------|------|
| `feat` | 新功能 | `feat: 新增银行流水 CSV 解析模块` |
| `fix` | 修复缺陷 | `fix: 修复对账金额闭合计精度错误` |
| `refactor` | 重构 | `refactor: 对账匹配器改用策略模式` |
| `style` | 样式/格式 | `style: 统一缩进为 4 空格` |
| `docs` | 文档 | `docs: 更新 README 快速启动指南` |
| `test` | 测试 | `test: 补充对账差异识别边界测试` |
| `chore` | 杂项 | `chore: 升级 langgraph 到 0.3.0` |

### 4. 执行提交
```bash
git add <相关文件>
git commit -m "<type>: <描述>"
```

### 5. 确认
提交后显示 commit hash，等待用户决定是否 push。

---

## 规则
- 一个 commit 只做一件事
- commit message 不使用英文（除非专有名词）
- 描述要能一眼看出做了什么，禁止"修改了一些东西"这类模糊描述
