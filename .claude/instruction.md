# 项目指令 — 银行对账 Agent

> 通用开发偏好（小步开发、提交规范、编码习惯）已定义在 `~/.claude/CLAUDE.md`。
> 通用 SOP 已定义在 `~/.claude/rules/workflow.md`。
> 本文件仅保留对账项目特有的技术约定。

## 1. 技术约定

- 金额字段使用 `Decimal` 类型，避免浮点精度问题
- 对账匹配逻辑必须可追溯，每次匹配结果记录匹配依据和容差
- 银行流水与总账数据导入必须支持多种格式（CSV、OFX、银行 API 等）
- 对账差异分级：自动匹配 / 人工确认 / 不可匹配
- 所有对账操作记录完整审计日志

## 2. 对账领域约束

- 开发前先定义匹配规则和容差阈值
- 容差阈值可配置，默认 0.02 元
- 银行账号、交易流水号等敏感信息在日志中掩码
- 对账批次状态机：pending → importing → matching → reviewing → completed
- 状态转换必须合法，不允许跳跃或回退（除人工干预）

## 3. 专项审查

详见 `.claude/rules/bank-reconciliation-finance-review.md`

## 4. 开发流程

通过 `/new-feature` 触发通用 SOP + 对账专项检查点。
详见 `.claude/skills/new-feature/SKILL.md`
