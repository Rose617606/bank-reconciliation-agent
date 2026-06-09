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

## 1. PostgreSQL 全链路集成测试 🔴

**现状**：API 测试用 `AsyncMock` 替代真实 DB session，数据从未真正写入 PostgreSQL。

**缺失场景**：

```
上传 CSV → 编码检测 → 列映射 → 逐行解析 → INSERT 入库
    → 查询批次列表 → 查询交易明细 → 查询异常记录
    → 跑对账匹配 → 查询匹配结果
```

**具体缺失的验证点**：

- [ ] `INSERT INTO import_batches` 后状态机流转（pending → importing → matched）
- [ ] `INSERT INTO bank_transactions` 后余额连续性校验
- [ ] 交易流水号唯一约束触发（`UniqueConstraint("account_id", "serial_no")`）
- [ ] JSONB `raw_row` 字段的正确序列化/反序列化
- [ ] Decimal(18,2) 精度在 PostgreSQL → Python 往返中不丢失
- [ ] 数据库连接池耗尽时的错误处理
- [ ] 事务回滚：解析中途失败，已入库数据是否回滚

**解除条件**：启动一个 PostgreSQL 实例（Supabase 免费库 或 本地 Docker）

**测试框架**：pytest + `sqlalchemy.ext.asyncio.AsyncSession` + 真实 PG

**预估工时**：2-3h（含环境搭建）

---

## 2. 文件上传 E2E（HTTP 层）🟡

**现状**：E2E 测试直接调 `MatchingEngine.reconcile()`，绕过了 HTTP。API 测试用 mock DB，文件上传只测了参数校验层。

**缺失场景**：

- [ ] `POST /api/v1/import/upload` + 真实 CSV 文件 → 返回 batch_id → 轮询状态直到完成
- [ ] 上传非 CSV 文件（.exe 伪装 .csv）→ 正确拒绝
- [ ] 上传超大文件（>10MB）→ 正确拒绝
- [ ] 上传空 CSV（只有 header 无数据行）→ 正确处理
- [ ] GBK 编码 CSV 上传后查询 → 中文无乱码

**解除条件**：缺口 1 解除后，FastAPI TestClient + 真实 DB session

**预估工时**：1-2h

---

## 3. LangGraph 完整图 stream 运行 🟡

**现状**：图结构、路由函数、各 node 独立测试都覆盖了。但没跑过一次完整的 `graph.stream()` 执行。

**缺失场景**：

- [ ] `graph.stream(initial_state)` 从头跑到尾，不触发 interrupt
- [ ] 带错误的 CSV → 触发 `human_review` interrupt → `Command(resume)` 恢复
- [ ] 带未知列的 CSV → `map_columns` 失败 → `llm_map_columns` → 置信度低 → interrupt
- [ ] checkpointer 持久化：interrupt 后进程重启，从 checkpoint 恢复继续
- [ ] 并发执行两个 batch 不互相干扰

**解除条件**：缺口 1 解除后（checkpointer 需要 PG）

**预估工时**：2-3h

---

## 4. 匹配引擎 API 端点 🟡

**现状**：匹配引擎核心逻辑测试覆盖充分（12 个测试），但匹配 API 端点没写。

**缺失的 API 端点测试**：

- [ ] `POST /api/v1/reconcile/run` — 提交对账任务，返回结果
- [ ] `GET /api/v1/reconcile/batches/{id}/report` — 查询对账报告（matched/unmatched/bank-only/ledger-only）
- [ ] `GET /api/v1/reconcile/batches/{id}/matches` — 查询匹配明细（含置信度、匹配类型）
- [ ] `PUT /api/v1/reconcile/matches/{id}` — 人工修正匹配（改置信度/备注）
- [ ] 对账报告导出（JSON/CSV）

**解除条件**：缺口 1 解除后

**预估工时**：1-2h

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
