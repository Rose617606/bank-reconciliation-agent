# 阶段 2：任务拆解

基于 Design Doc（`docs/design/bank-statement-import.md`），拆成 10 个独立可提交的任务。

---

## Task 1：项目骨架 + 数据库模型

| 内容   | 说明                                                                            |
|--------|---------------------------------------------------------------------------------|
| 初始化 | pyproject.toml、requirements.txt、.gitignore                                     |
| 配置   | config.py（环境变量加载：DB URL、API Key、CORS）                                 |
| 数据库 | database.py（async_session_factory）、main.py（FastAPI app + CORS）              |
| ORM 模型 | models/ 5 张表（bank_config、bank_account、import_batch、bank_transaction、import_error） |
| 迁移   | Alembic 初始化 + 首次迁移脚本                                                    |
| 验证   | main.py 启动 FastAPI，Alembic 能在 Supabase 建表                                 |
| 依赖   | 无                                                                               |
| 预估   | ~6 个文件                                                                        |

---

## Task 2：银行配置管理

| 内容      | 说明                                                       |
|-----------|------------------------------------------------------------|
| YAML 加载 | 读取 config/banks/*.yaml → Pydantic 校验 → 返回配置对象    |
| CRUD API  | GET/POST/PUT/DELETE /api/v1/banks + 启用/禁用              |
| 验证      | pytest 单元测试 + curl 测试所有端点                        |
| 依赖      | Task 1                                                     |
| 预估      | ~4 个文件                                                  |

---

## Task 3：CSV 解析服务

| 内容     | 说明                                                  |
|----------|-------------------------------------------------------|
| 编码检测 | chardet 自动检测 + 兜底用配置指定编码                 |
| 列映射   | 按 YAML 配置的 columns 字段映射 CSV header → 标准字段 |
| 金额清洗 | 去千分位逗号/货币符号，借贷方向转正负号               |
| 日期解析 | 按 date_format 解析                                   |
| 验证     | pytest：正常 CSV / 缺列 CSV / 编码异常 CSV            |
| 依赖     | Task 2                                                |
| 预估     | ~3 个文件                                             |

---

## Task 4：导入流程（无 LangGraph，直接入库）

| 内容     | 说明                                                                 |
|----------|----------------------------------------------------------------------|
| 文件接收 | POST /api/v1/import/upload — UUID 重命名、SHA256 查重、MIME 校验     |
| 批量解析 | 逐行解析 → 校验 → 正确行入 bank_transactions、错误行入 import_errors |
| 批次管理 | GET /batches、GET /batches/{id}、GET /batches/{id}/errors            |
| 验证     | curl 上传 CSV → 查批次状态 → 查交易明细                              |
| 依赖     | Task 3                                                               |
| 预估     | ~3 个文件                                                            |

---

## Task 5：LLM 列映射兜底

| 内容        | 说明                                                          |
|-------------|---------------------------------------------------------------|
| Prompt 设计 | 截取 CSV 前 5 行 → LLM 推断列映射 → 返回 JSON                 |
| 集成        | 配置文件匹不上时触发；置信度 ≥ 0.8 自动应用，< 0.8 → 人工确认 |
| 验证        | pytest：模拟 LLM 返回 → 校验 Pydantic 解析                    |
| 依赖        | Task 4                                                        |
| 预估        | ~2 个文件                                                     |

---

## Task 6：LangGraph Import Graph

| 内容         | 说明                                                                                       |
|--------------|--------------------------------------------------------------------------------------------|
| State 定义   | ImportState TypedDict                                                                      |
| Graph 节点   | detect_encoding → map_columns → llm_map_columns(兜底) → parse_rows → validate_rows → complete_batch |
| interrupt    | 列映射置信度低 → interrupt；校验有错误 → interrupt                                         |
| resume       | POST /batches/{id}/resolve → Command(resume=...) → 重新校验                                |
| Checkpointer | langgraph-checkpoint-postgres 持久化状态                                                   |
| 验证         | pytest：正常流程 / interrupt 中断 / resume 恢复 / 多轮修正                                 |
| 依赖         | Task 5                                                                                     |
| 预估         | ~2 个文件                                                                                  |

---

## Task 7：对账匹配引擎（4-pass cascade）

| 内容     | 说明                                                             |
|----------|------------------------------------------------------------------|
| Pass 1-3 | 精确匹配 → 规则匹配（容差+日期）→ 模糊匹配（rapidfuzz）         |
| Pass 4   | 1:N / N:1 聚合匹配（金额求和 + 日期窗口）                        |
| 置信度   | 每笔匹配标注 confidence → 低于阈值走 HITL                        |
| 验证     | pytest：精确能配上 / 容差能配上 / 模糊能配上 / 1:N 能配上 / 不该配的配不上 |
| 依赖     | Task 6                                                           |
| 预估     | ~2 个文件                                                        |

---

## Task 8：前端页面（htmx）

| 内容                | 说明                                              |
|---------------------|---------------------------------------------------|
| static/index.html   | 上传页：银行选择 + 账户选择 + 文件拖拽 + 进度反馈 |
| static/batches.html | 批次列表：表格 + 状态徽章                         |
| static/batch.html   | 批次详情：概览 + 交易预览表                       |
| static/review.html  | 错误审核：错误列表 + 操作选项 + 提交              |
| static/style.css    | 全局样式                                          |
| 验证                | 浏览器打开 → 上传 CSV → 查看批次 → 审核错误       |
| 依赖                | Task 6                                            |
| 预估                | ~5 个文件                                         |

---

## Task 9：部署

| 内容     | 说明                                                   |
|----------|--------------------------------------------------------|
| Supabase | 创建项目 → 获取 DATABASE_URL → 跑 Alembic              |
| Render   | 连 GitHub → 设环境变量 → 启动 FastAPI                  |
| Vercel   | static/ 目录部署 → 设 API_BASE_URL                     |
| 验证     | Vercel 域名上传 CSV → Render 处理 → Supabase 能看到数据 |
| 依赖     | Task 8                                                 |
| 预估     | 配置为主                                               |

---

## Task 10：测试 + 文档

| 内容     | 说明                                             |
|----------|--------------------------------------------------|
| 单元测试 | CSV 解析 / 匹配引擎 / 列映射 / LangGraph graph   |
| 集成测试 | 上传 → 解析 → 入库 → 错误处理 全链路             |
| 测试数据 | tests/fixtures/ 模拟 CSV（正常+异常+编码混搭）   |
| 文档     | README.md（架构图 + 快速启动 + 部署指南）        |
| 依赖     | Task 9                                           |
| 预估     | ~6 个文件                                        |

---

## 依赖关系

```
Task 1 (骨架+模型)
    └─► Task 2 (银行配置)
            └─► Task 3 (CSV 解析)
                    └─► Task 4 (导入流程)
                            └─► Task 5 (LLM 兜底)
                                    └─► Task 6 (LangGraph)
                                            ├─► Task 7 (匹配引擎)
                                            └─► Task 8 (前端)
                                                    └─► Task 9 (部署)
                                                            └─► Task 10 (测试+文档)
```
