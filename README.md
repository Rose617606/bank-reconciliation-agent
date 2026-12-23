> **English Summary** *(Full Chinese documentation below)*
>
> **Bank Reconciliation AI Agent** — Automated bank-to-ledger reconciliation system built with **LangGraph, FastAPI, htmx, PostgreSQL (Supabase), and DeepSeek LLM**.
>
> - **3-Pass Matching Cascade:** Pass 1 exact match (amount + date + account) → Pass 2 tolerance match (±0.02, ±3 days) → Pass 3 LLM semantic counterparty matching for company name variants.
> - **Human-in-the-Loop (HITL):** LangGraph `interrupt/resume` 4-panel review UI (matched / bank-only / ledger-only / duplicate rejected) + carry-forward unmatched pool. LLM suggestions never auto-confirm.
> - **Production Quality:** PostgreSQL checkpointer state persistence, JSONB raw-row audit trails, and 160 automated `pytest` tests.
> - *Localization:* Validated on Chinese bank CSVs (ICBC, CMB, BOC); the state machine and matching engine are locale-agnostic and easily adaptable to US/EU formats (CSV/OFX, QuickBooks, Xero, Stripe).

---

# 银行对账 Agent (Bank Reconciliation Agent)

LangGraph + FastAPI + htmx 构建的银行对账自动化系统，展示财务领域工程能力。

## 架构

```
static/ (htmx + HTML) → FastAPI → LangGraph → PostgreSQL (Supabase)
       前端              后端     工作流引擎       持久化
                              ↘ DeepSeek API (LLM 兜底)
```

## 核心能力

| 模块 | 说明 |
|------|------|
| CSV 解析 | 编码检测 (chardet) + YAML 配置化列映射 + 金额清洗 |
| 银行适配 | 工商银行 (GBK/借貸分列)、招商银行 (UTF-8/借贷标志)、中国银行 (UTF-8/借貸分列) |
| LLM 兜底 | 未知格式 CSV → DeepSeek 自动推断列映射 → 人工确认 |
| 对账引擎 | **3-pass 级联**：Pass 1 精确匹配(金额+日期+银行账号) → Pass 2 日期容差匹配 → Pass 3 LLM 语义建议(收付方名称变体识别) |
| LLM 语义匹配 | Pass 3 识别"腾讯科技" vs "深圳市腾讯计算机系统有限公司"等名称变体，标注建议关联，**不自动确认**，等待人工审核 |
| HITL 审核 | LangGraph interrupt/resume：4 区审核面板（已匹配/仅银行有/仅总账有/重复拒绝）+ 手动关联 + 驳回匹配 |
| 未匹配处理 | **存入未匹配池**（下期自动重新比对），不直接丢弃 |
| PostgreSQL 持久化 | LangGraph checkpointer 使用 PostgreSQL，状态持久化，支持中断恢复 |
| 审计追溯 | JSONB raw_row 保留原始数据，完整操作审计 |

## 对账匹配流程

```
银行流水 ──→ Pass 1: 金额 + 日期 + 银行账号 精确匹配 (置信度 1.00)
  剩余 ──→ Pass 2: 金额容差 0.02 + 日期容差 3 天 (置信度 0.90-0.99)
  剩余 ──→ Pass 3: LLM 语义分析收付方名称 → 标注建议关联 (置信度 0.65-0.89)
  剩余 ──→ 人工审核面板：确认差异 / 手动关联 / 存入未匹配池
```

## 快速启动

```bash
# 安装依赖
pip install -e ".[dev]"

# 配置环境变量
cp .env.example .env
# 编辑 .env 填入 DATABASE_URL、LLM_API_KEY 等

# 启动开发服务器（自动建表 + 同步银行配置）
uvicorn main:app --reload --port 8000
```

## API 端点

### 银行配置
| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/v1/banks` | 银行列表 |
| GET | `/api/v1/banks/options` | 下拉框 HTML 选项 |
| POST | `/api/v1/banks/sync` | 从 YAML 同步配置到 DB |
| GET/PUT/DELETE | `/api/v1/banks/{name}` | 银行 CRUD |

### 导入
| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/v1/import/upload` | 上传 CSV（直接入库） |
| POST | `/api/v1/import/upload-graph` | 上传 CSV（LangGraph + HITL） |
| POST | `/api/v1/import/batches/{id}/review` | 提交人工审核决定 |
| GET | `/api/v1/import/batches` | 批次列表 |
| GET | `/api/v1/import/batches/{id}` | 批次详情 |
| GET | `/api/v1/import/batches/{id}/errors` | 异常详情 |

### 对账
| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/v1/reconcile/run` | 运行对账（3-pass 匹配） |
| GET | `/api/v1/reconcile/report` | 查询对账报告 |
| POST | `/api/v1/reconcile/run-graph` | LangGraph 对账 + HITL 审核 |
| POST | `/api/v1/reconcile/review` | 提交人工审核决定 |
| GET | `/api/v1/reconcile/result-html` | 对账结果 HTML 片段 |

## 测试

```bash
pytest tests/ -v        # 160 个测试
pytest --cov            # 覆盖率报告
```

## 部署

```
Vercel (static/)  ──→  Render (FastAPI)  ──→  Supabase (PostgreSQL)
    免费                 免费 750h/月             免费 500MB
```

## 参考项目

- [Transaction-Reconciliation-Engine](https://github.com/kingsleyonoh/Transaction-Reconciliation-Engine) — 4-pass 匹配级联设计
- [bank2ynab](https://github.com/bank2ynab/bank2ynab) — 配置化 CSV 解析模式
- [reconPy](https://pypi.org/project/reconPy/) — 评分制对账匹配引擎
