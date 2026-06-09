# 测试缺口分析

> 生成日期: 2026-06-09 | 当前测试总数: 104 passed

## 缺口总览

| # | 缺口 | 严重度 | 阻塞原因 | 建议时机 |
|---|------|:---:|------|------|
| 1 | PostgreSQL 全链路集成测试 | 🔴 高 | 需要 PostgreSQL 实例 | 数据库就绪后第一优先 |
| 2 | 文件上传 E2E（HTTP） | 🟡 中 | 依赖缺口 1 | 缺口 1 之后 |
| 3 | LangGraph 完整图 stream 运行 | 🟡 中 | 依赖 PG checkpointer | 缺口 1 之后 |
| 4 | 匹配引擎 API 端点对账测试 | 🟡 中 | 依赖缺口 1 | 缺口 1 之后 |
| 5 | LLM 真实调用测试 | 🟢 低 | 需要 DeepSeek API Key | 按需 |
| 6 | 并发/竞态测试 | 🟢 低 | 需要 PostgreSQL | 上线前 |
| 7 | 性能基准测试 | 🟢 低 | 无阻塞 | 上线前 |
| 8 | 浏览器端 UI 交互测试 (Playwright) | 🟡 中 | 需要本地服务启动 | Phase A 之后 |

---

## 1. PostgreSQL 全链路集成测试 ✅ 已完成

**测试文件**：`tests/test_integration.py`（22 个测试，3.90s）

**覆盖情况**：

- [x] `INSERT INTO import_batches` 后状态机流转（pending → importing → completed / needs_review / failed）
- [x] `INSERT INTO bank_transactions` 后余额连续性校验
- [x] 交易流水号唯一约束触发（`UniqueConstraint("account_id", "serial_no")`）
- [x] 不同账户相同流水号不冲突
- [x] ImportError 入库和 resolution 状态流转
- [x] JSONB `raw_row` 字段的正确序列化/反序列化（简单/嵌套/空对象）
- [x] Decimal(18,2) 精度在 PostgreSQL → Python 往返中不丢失（含边界值）
- [ ] 数据库连接池耗尽时的错误处理（P3 延后）
- [x] 事务回滚：解析中途失败，已入库数据回滚

---

## 2. 文件上传 E2E（HTTP 层）✅ 已完成

**测试文件**：`tests/test_e2e_http.py`（12 个测试，2.72s）

**覆盖情况**：

- [x] `POST /api/v1/import/upload` + 真实 CSV 文件 → 返回 batch_id → 查询状态
- [x] 上传 .exe 文件 → 正确拒绝（400）
- [x] 上传二进制伪装 .csv → 正确拒绝（400）
- [x] 上传超大文件（>10MB）→ 正确拒绝（400）
- [ ] 上传空 CSV → 正确处理（已有测试但需确认预期行为）
- [x] GBK 编码 CSV 上传后查询 → 交易明细正确
- [x] 修复：`ImportBatchResponse` / `ImportErrorResponse` 缺失 `from_attributes = True`

**解除条件**：缺口 1 解除后，FastAPI TestClient + 真实 DB session

**预估工时**：1-2h

---

## 3. LangGraph 完整图 stream 运行 ✅ 已完成

**测试文件**：`tests/test_langgraph_integration.py`（11 个测试，1.17s）

**覆盖情况**：

- [x] `graph.ainvoke(initial_state)` 从头跑到尾，不触发 interrupt（happy path）
- [x] 带错误的 CSV → 收集到 import_errors，needs_review=True
- [x] 带未知列的 CSV → `map_columns` 失败 → 路由到 `llm_map_columns`
- [ ] checkpointer 持久化：interrupt 后进程重启，从 checkpoint 恢复（Phase C）
- [x] 两个独立 batch 执行不互相干扰
- [x] 三个银行 fixture CSV 的全图执行验证

**发现并修复的 bug**：
- `node_map_columns`、`node_llm_map_columns`、`node_validate_rows` 使用 in-place state mutation 而非 return dict，导致 `review_type` 等字段在 LangGraph 状态合并中丢失。已改为 return dict 方式。

**解除条件**：缺口 1 解除后（checkpointer 需要 PG）

**预估工时**：2-3h

---

## 4. 匹配引擎 API 端点 ✅ 已完成

**新增文件**：
- `schemas/reconcile_schemas.py` — 对账相关 Pydantic schemas
- `services/reconcile_service.py` — DB → MatchingEngine 桥接层
- `api/v1/reconcile_routes.py` — 对账 API 路由
- `tests/test_reconcile_api.py` — 7 个 E2E 测试，1.82s

**覆盖情况**：

- [x] `POST /api/v1/reconcile/run` — 提交对账任务，返回报告
- [x] `GET /api/v1/reconcile/batches/{id}/report` — 查询对账报告
- [x] 匹配明细含置信度、匹配类型、金额差、日期差
- [x] `PUT /api/v1/reconcile/matches/{id}/correct` — 人工修正（confirm/reject/modify）
- [x] 空批次返回空报告（不崩溃）
- [x] 不存在的批次返回 total_bank=0

---

## 5. LLM 真实调用测试 🟢

**现状**：LLM 列映射的 JSON 解析、置信度判断都测了，但从未真正调过 API。

**缺失场景**：

- [ ] 给一个未知格式的 CSV（列名全是中文但顺序乱），LLM 能否正确映射
- [ ] DeepSeek API 超时/返回非 JSON → 错误处理
- [ ] API Key 无效 → 错误提示
- [ ] 响应包含非标准列名（幻觉）→ `needs_human_review` 拦截

**解除条件**：配置 `DEEPSEEK_API_KEY` 环境变量 + 网络可达

**预估工时**：1h

---

## 6. 并发/竞态测试 🟢

**缺失场景**：

- [ ] 同一账户同时上传两个 CSV → 不会互相污染
- [ ] 同一 batch 同时执行对账和人工审核 → 状态锁
- [ ] 多个 worker 同时匹配 → 不会重复匹配

**解除条件**：缺口 1 解除后

**预估工时**：1-2h

---

## 7. 性能基准测试 🟢

**缺失场景**：

- [ ] 1000 笔银行流水 vs 1000 笔总账分录 → 对账时间 < 5s
- [ ] 10000 笔 → 对账时间 < 30s
- [ ] CSV 解析 1000 行 → < 1s

**预估工时**：1h

---

## 8. 浏览器端 UI 交互测试 (Playwright) 🟡

**背景说明**

我们的前端技术栈：

```
static/index.html   ── 纯 HTML 文件（标记语言，不是编程语言）
static/batches.html ── 纯 HTML 文件
static/style.css    ── 纯 CSS
htmx (CDN)          ── JS 库，别人写的，我们不写一行 JS
```

所以**前端层面不存在可单元测试的"代码"**（没有 JS 函数、没有组件逻辑）。

动态 HTML 片段由 **Python FastAPI 端点**生成（如 `GET /api/v1/import/batches-table`），这些已经用 pytest 测过了（`test_api.py`）。

**那还缺什么？**

pytest 能验证"后端返回的 HTML 字符串是否正确"，但无法验证浏览器里的**真实渲染效果和交互流程**：

```
pytest 能测的 ──── Python → 返回的 HTML 内容对不对  ✅ 已覆盖
pytest 测不了的 ── 浏览器打开 → 点击按钮 → htmx 插入 DOM → 样式对不对  ❌ 待补
```

**Playwright 为什么合适**

Playwright 支持 Python 写测试，和项目同仓库、同 pytest 运行：

- htmx 局部刷新 DOM 后 → `expect(page.locator(...)).to_contain_text("匹配成功")`
- 它不关心页面是 React 渲染还是 htmx 渲染，只看最终 DOM
- 内置自动等待（元素可交互后自动点击），不需要显式 sleep

**缺失场景**：

- [ ] 打开上传页 → 银行下拉框自动加载 → 选择银行 → 选 CSV 文件 → 点上传 → 显示 batch 结果
- [ ] 上传完成后 → 刷新批次列表 → 新批次出现在表格第一行
- [ ] 点击批次行 → htmx 加载交易明细 → 表格渲染正确
- [ ] GBK 编码 CSV 上传后 → 页面中文无乱码
- [ ] 错误场景：上传非 CSV 文件 → 页面显示错误提示（红色文案）
- [ ] 批次列表每 10 秒自动刷新（`hx-trigger="every 10s"`）

**解除条件**：`uvicorn main:app` 本地启动 + `pip install playwright`

**测试框架**：Playwright (Python API) + `playwright test` 或 `pytest-playwright`

**预估工时**：2-3h

---

## 建议优先级

```
Phase A（数据库就绪后立即做）:
  ├─ 1. PostgreSQL 全链路集成测试  ← 解除后续所有阻塞
  ├─ 2. 文件上传 E2E (HTTP)
  ├─ 4. 匹配 API 端点对账测试
  └─ 3. LangGraph 完整图 stream 运行

Phase B（功能稳定后补）:
  ├─ 5. LLM 真实调用测试
  └─ 8. 浏览器端 UI 交互测试 (Playwright)

Phase C（上线前）:
  ├─ 6. 并发/竞态测试
  └─ 7. 性能基准测试
```
