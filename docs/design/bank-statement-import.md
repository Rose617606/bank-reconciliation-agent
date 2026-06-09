# 技术方案：银行流水文件导入与解析

## 1. 总体架构

```
┌──────────────────────────────────────────────────────────┐
│                     部署拓扑                               │
│  Vercel (静态前端)    Render (Python API)   Supabase (DB)  │
│  htmx + HTML       FastAPI + LangGraph    PostgreSQL      │
└──────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────┐
│                   前端 (htmx + HTML)                      │
│  Vercel 托管  │  上传页 → 批次列表 → 错误审核 → 对账结果   │
├─────────────────────────────────────────────────────────┤
│                   后端 (FastAPI)                          │
│  Render 托管   │  REST API 端点                           │
├─────────────────────────────────────────────────────────┤
│                  服务层 (Service Layer)                   │
│  ┌──────────────┐  ┌──────────────┐  ┌───────────────┐  │
│  │ BankConfig   │  │ CSVParser    │  │ MatchEngine   │  │
│  │ Service      │  │ Service      │  │ Service       │  │
│  └──────────────┘  └──────────────┘  └───────────────┘  │
├─────────────────────────────────────────────────────────┤
│                   AI 增强层 (LangGraph)                   │
│  ┌──────────────┐  ┌──────────────┐  ┌───────────────┐  │
│  │ LLM Column   │  │ Validation   │  │ HITL Review   │  │
│  │ Mapper       │  │ Graph        │  │ Graph         │  │
│  └──────────────┘  └──────────────┘  └───────────────┘  │
├─────────────────────────────────────────────────────────┤
│                持久层 (Supabase PostgreSQL)               │
│  bank_accounts │ bank_transactions │ import_batches       │
│  bank_configs  │ import_errors     │ audit_log            │
└─────────────────────────────────────────────────────────┘
```

---

## 2. 技术选型

| 层级 | 技术 | 理由 |
|------|------|------|
| 前端 | 纯 HTML + htmx | 零 JS 代码、Vercel 原生托管、比上个项目进步（前后端分离） |
| 后端 | FastAPI | 异步支持、自动 OpenAPI、文件上传内置 |
| ORM | SQLAlchemy 2.0 (async) | mapped_column 风格、异步支持、Decimal 原生支持 |
| 数据库 | PostgreSQL (Supabase) | 免费 500MB、Decimal 精确、JSONB 支持、用户已熟悉 |
| CSV 解析 | Python csv 模块 + chardet | 标准库稳定、chardet 自动检测编码 |
| 银行配置 | YAML 文件 + Pydantic 校验 | 人类可读写、类型安全 |
| 工作流编排 | LangGraph | interrupt 原生支持、状态持久化、checkpointer |
| LLM 兜底 | OpenAI API 兼容接口 (DeepSeek) | 列映射推断、描述语义理解 |
| 模糊匹配 | rapidfuzz | 初筛过滤明显无关项，减少 LLM 调用 |
| 部署 | Vercel + Render + Supabase | 全免费额度、前后端分离、面试展示专业 |

---

## 3. 数据模型

### 3.1 ER 图

```
bank_configs ──────────────────────────────────────────────
    id (UUID PK)
    bank_name (str, unique)        # 工商银行
    display_name (str)             # 中国工商银行
    encoding (str)                 # GBK
    skip_rows (int)                # 1
    column_mapping (JSONB)         # {transaction_date: ["交易日期"], ...}
    date_format (str)              # %Y%m%d
    amount_direction (str)         # sign | dr_cr | reverse_sign
    is_active (bool)
    created_at / updated_at

bank_accounts ──────────────────────────────────────────────
    id (UUID PK)
    account_number (str)           # 掩码存储：6222****1234
    account_name (str)
    bank_name (str)                # FK → bank_configs.bank_name
    currency (str, default "CNY")
    is_active (bool)

import_batches ──────────────────────────────────────────────
    id (UUID PK)
    account_id (UUID FK)
    bank_config_id (UUID FK)
    original_filename (str)        # 原始文件名
    stored_filename (str)          # UUID 重命名后的文件名
    file_hash (str)                # SHA256，防重复上传
    status (enum)                  # pending|parsing|validating|needs_review|completed|failed
    total_rows (int)
    matched_rows (int)
    error_rows (int)
    langgraph_thread_id (str)      # LangGraph checkpointer thread
    created_at / updated_at

bank_transactions ───────────────────────────────────────────
    id (UUID PK)
    batch_id (UUID FK)
    account_id (UUID FK)
    transaction_date (date)
    posting_date (date, nullable)
    amount (Decimal(18,2))         # 正数=收入，负数=支出
    currency (str, default "CNY")
    counterparty (str, nullable)   # 对方户名
    summary (str)                  # 摘要
    serial_no (str)                # 银行交易流水号
    direction_raw (str, nullable)  # 原始借贷方向
    amount_raw (str)               # 原始金额字符串（审计用）
    balance (Decimal(18,2), nullable)  # 交易后余额
    match_status (enum)            # pending|matched|unmatched|partial
    confidence (Decimal(3,2), nullable)  # 匹配置信度 0.00-1.00
    raw_row (JSONB)                # 原始 CSV 行数据（审计用）
    created_at

import_errors ───────────────────────────────────────────────
    id (UUID PK)
    batch_id (UUID FK)
    row_number (int)               # CSV 行号
    column_name (str, nullable)    # 出错的列
    raw_value (str, nullable)      # 原始值
    error_type (enum)              # missing_field|invalid_amount|invalid_date|duplicate|balance_mismatch|unknown
    error_message (str)
    suggested_fix (str, nullable)  # LLM 建议修正值
    resolution (enum)              # unresolved|corrected|skipped|rejected
    resolved_by (str, nullable)
    resolved_at (datetime, nullable)

bank_configs (YAML 文件结构) ───────────────────────────────
# config/banks/icbc.yaml
bank_name: icbc
display_name: 中国工商银行
encoding: GBK
skip_rows: 1
header_row: 0
columns:
  transaction_date: ["交易日期", "记账日期"]
  posting_date: ["起息日"]
  amount: ["交易金额", "发生额"]
  counterparty: ["对方户名", "对方账户名称"]
  summary: ["摘要", "交易摘要", "用途"]
  serial_no: ["交易流水号", "流水号"]
  direction: ["借贷方向", "借贷标志"]    # 收/支 or dr/cr
  balance: ["余额", "账户余额"]
date_format: "%Y%m%d"
amount_format:
  remove_chars: [",", "¥", "￥", " "]
  sign_from_direction: true          # 从借贷方向推断正负号
  direction_values:
    debit: ["借", "支出", "dr", "debit"]
    credit: ["贷", "收入", "cr", "credit"]
```

### 3.2 关键设计决策

**金额存储：**
- 统一转为正负号表示：收入=正(+)，支出=负(-)
- 保留 `amount_raw` 和 `direction_raw` 原始值用于审计
- 全部使用 `Decimal(18,2)`，JSON 序列化用 `str(Decimal)` 或 `DecimalEncoder`

**唯一性约束：**
- `(account_id, serial_no, transaction_date)` 联合唯一索引
- 重复上传同一文件通过 `file_hash` 检测

**审计追溯：**
- `raw_row` (JSONB) 保留原始 CSV 行
- 所有状态变更写入 `audit_log` 表

---

## 4. 核心流程设计

### 4.1 CSV 导入完整流程

```
用户上传 CSV → 银行选择
    │
    ▼
┌──────────────────────────────────────┐
│ 1. 文件接收                           │
│  - UUID 重命名                        │
│  - 校验 MIME type (text/csv)          │
│  - 计算 SHA256                        │
│  - 查重（同 hash 拒绝）                │
└──────────┬───────────────────────────┘
           ▼
┌──────────────────────────────────────┐
│ 2. 编码检测                           │
│  - chardet 自动检测编码               │
│  - 兜底用 bank_config.encoding        │
│  - 尝试 UTF-8 → GBK → GB2312          │
└──────────┬───────────────────────────┘
           ▼
┌──────────────────────────────────────┐
│ 3. 列映射                             │
│  - 读取 CSV header                    │
│  - 按 bank_config.columns 映射        │
│  ┌─ 映射成功（所有必填字段都有对应列）  │
│  │   └→ 进入步骤 4                    │
│  └─ 映射失败（有必填字段找不到列）     │
│      └→ LLM 兜底（见 4.3）            │
└──────────┬───────────────────────────┘
           ▼
┌──────────────────────────────────────┐
│ 4. 逐行解析 + 校验                    │
│  - 金额清洗（去千分位、货币符号）       │
│  - 日期解析（按 date_format）         │
│  - 借贷方向 → 正负号转换              │
│  - 必填字段检查                       │
│  - 通过 → bank_transactions（预存）   │
│  - 失败 → import_errors               │
└──────────┬───────────────────────────┘
           ▼
┌──────────────────────────────────────┐
│ 5. 后校验                             │
│  - 流水号重复检测（DB 查询）           │
│  - 余额连续性（如有余额列）            │
│  - 重复 → import_errors               │
└──────────┬───────────────────────────┘
           ▼
    ┌──────┴──────┐
    │ error_rows  │
    │    > 0 ?    │
    └──┬──────┬──┘
   Yes │      │ No
       ▼      ▼
┌──────────┐  ┌──────────────────┐
│ LangGraph │  │ 全部通过           │
│ interrupt │  │ batch → completed │
│ (见 4.4)  │  │ 数据正式入库       │
└──────────┘  └──────────────────┘
```

### 4.2 对账匹配引擎（4-Pass Cascade）

> 借鉴 reconPy + US Patent 10,943,196 + Transaction-Reconciliation-Engine

```
输入: bank_transactions (银行流水) vs general_ledger (总账，后续功能)

Pass 1: 精确匹配 (confidence = 1.00)
    ├── 金额 完全相等
    ├── 交易日期 完全相等
    ├── 流水号/凭证号 完全相等
    └── → 自动标记为 matched

Pass 2: 规则匹配 (confidence = 0.90 ~ 0.99)
    ├── 金额容差 ≤ 0.02 元
    ├── 日期偏移 ≤ 3 天
    ├── 流水号/摘要 精确一致
    └── → 自动标记为 matched

Pass 3: 模糊匹配 (confidence = 0.70 ~ 0.89)
    ├── 金额容差 ≤ 0.02 元
    ├── 日期偏移 ≤ 7 天
    ├── 摘要 rapidfuzz 相似度 ≥ 80%
    └── → 标记为 matched，但需要人工抽查

Pass 4: 1:N / N:1 / N:M 聚合匹配 (confidence = 0.50 ~ 0.69)
    ├── 金额聚合（一方的多笔之和 = 另一方的一笔）
    ├── 日期在同一窗口内（≤ 7 天）
    ├── 摘要有关联（同客户/同业务类型）
    └── → 标记为 partial，需要人工确认

Pass 5: 未匹配 & 残留
    └── → LangGraph interrupt，人工审核
```

### 4.3 LLM 兜底：列映射推断

```
触发条件：配置文件中的所有备选列名都无法匹配 CSV header

流程：
    ┌─────────────────────────────────────┐
    │ 截取 CSV 前 5 行（含 header）        │
    │ + 必填字段列表                        │
    │ + 可选字段列表                        │
    └──────────┬──────────────────────────┘
               ▼
    ┌─────────────────────────────────────┐
    │ Prompt → LLM                        │
    │ "以下是银行 CSV 文件的表头和前几行，  │
    │  请推断每列对应的标准字段。"           │
    └──────────┬──────────────────────────┘
               ▼
    ┌─────────────────────────────────────┐
    │ LLM 返回 JSON:                      │
    │ {                                   │
    │   "transaction_date": "交易时间",    │
    │   "amount": "金额(元)",              │
    │   "confidence": {                   │
    │     "transaction_date": 0.95,        │
    │     "amount": 0.98                   │
    │   }                                 │
    │ }                                   │
    └──────────┬──────────────────────────┘
               ▼
    ┌──────┴──────┐
    │ 所有字段     │
    │ confidence   │
    │  ≥ 0.80 ?   │
    └──┬──────┬──┘
    Yes│      │No
       ▼      ▼
    自动应用  LangGraph interrupt
             展示推断结果
             人工确认/修正
               │
               ▼
         Command(resume)
         应用最终映射
```

### 4.4 LangGraph 状态机

```
State 定义:
    class ImportState(TypedDict):
        batch_id: str
        account_id: str
        bank_config_id: str
        file_path: str
        encoding: str
        column_mapping: dict          # 最终列映射
        raw_rows: list[dict]          # 解析后的原始行
        parsed_transactions: list[dict]  # 通过校验的交易
        import_errors: list[dict]     # 校验失败项
        llm_column_suggestion: dict   # LLM 推断的列映射
        needs_review: bool
        review_decisions: dict        # 人工修正决策

Graph 结构:
    START
      │
      ▼
    detect_encoding ──────────────┐
      │                           │
      ▼                           │
    map_columns ─── 失败 ───► llm_map_columns
      │                           │
      │ 成功                       │
      ▼                           ▼
    parse_rows ◄── 人工确认 ── [interrupt] ◄─ 置信度低
      │                           ▲
      ▼                           │
    validate_rows                 │ 修正后 resume
      │                           │
      ├── 全部通过 ──► complete_batch
      │
      └── 有错误 ──► [interrupt] ──► 人工审核 ──► resume ──► complete_batch
```

---

## 5. 前端页面设计（htmx + HTML）

所有页面为纯静态 HTML，通过 htmx 属性发 AJAX 请求到 Render 上的 FastAPI 后端。

```
页面 1: index.html（上传页）
       ├── 选择银行（<select> 从 GET /api/v1/banks 加载）
       ├── 选择账户（<select> 从 GET /api/v1/accounts 加载）
       ├── <input type="file"> 上传 CSV
       ├── hx-post="/api/v1/import/upload" 提交
       └── hx-target="#result" 局部刷新显示进度

页面 2: batches.html（批次列表）
       ├── hx-get="/api/v1/import/batches" 加载表格
       └── 每行：<a href="batch.html?id=xxx"> 跳转详情

页面 3: batch.html（批次详情）
       ├── hx-get="/api/v1/import/batches/{id}" 加载
       ├── 已解析交易预览表（前 100 行）
       └── 有错误时显示"进入审核"链接

页面 4: review.html（错误审核 — HITL）
       ├── hx-get="/api/v1/import/batches/{id}/errors" 加载错误列表
       ├── 每行：radio（接受建议/手动修改/跳过）+ text input（修正值）
       └── hx-post="/api/v1/import/batches/{id}/resolve" 提交 → trigger LangGraph resume
```

### 前后端交互

```
浏览器 (Vercel)              FastAPI (Render)
    │                            │
    ├── GET /api/v1/banks ──────►│  返回银行列表 JSON
    │                            │
    ├── POST /api/v1/import/upload ►│  文件 + form → 解析 → 返回 batch_id
    │   (htmx: multipart)        │
    │                            │
    ├── GET /api/v1/import/batches/{id} ►│  返回批次状态 + 交易预览
    │                            │
    ├── GET /api/v1/import/batches/{id}/errors ►│  返回错误列表 + LLM 建议
    │                            │
    ├── POST .../resolve ───────►│  → LangGraph resume → 重新校验 → 返回结果
    │   {decisions: [...]}       │
```

---

## 6. 项目目录结构

```
bank-reconciliation-agent/
├── main.py                         # FastAPI app 入口
├── config.py                       # 环境变量、DB URL、应用配置
├── database.py                     # async_session_factory + get_db
│
├── static/                         # 前端静态文件 → 部署到 Vercel
│   ├── index.html                  # 上传页
│   ├── batches.html                # 批次列表
│   ├── batch.html                  # 批次详情
│   ├── review.html                 # 错误审核 (HITL)
│   └── style.css                   # 全局样式
│
├── models/                         # SQLAlchemy ORM 模型
│   ├── bank_account.py
│   ├── bank_config.py
│   ├── bank_transaction.py
│   ├── import_batch.py
│   └── import_error.py
│
├── schemas/                        # Pydantic 模型
│   ├── import_schemas.py
│   └── bank_schemas.py
│
├── api/                            # FastAPI 路由
│   └── v1/
│       ├── import_routes.py
│       └── bank_routes.py
│
├── services/                       # 业务逻辑
│   ├── bank_config_service.py      # 银行配置管理
│   ├── csv_parser_service.py       # CSV 解析 + 编码检测
│   ├── import_service.py           # 导入流程编排
│   └── matching_service.py         # 对账匹配引擎（4-pass）
│
├── graphs/                         # LangGraph 状态图
│   ├── import_graph.py             # 导入 + 校验 + HITL
│   └── matching_graph.py           # 对账匹配流程
│
├── llm/                            # LLM 相关
│   └── column_mapper.py            # LLM 列映射推断
│
├── config/
│   └── banks/                      # 银行 YAML 配置
│       ├── icbc.yaml
│       └── cmb.yaml
│
├── tests/
│   ├── test_csv_parser.py
│   ├── test_matching_service.py
│   ├── test_import_graph.py
│   └── fixtures/                   # 测试用 CSV 样本
│       ├── icbc_sample.csv
│       └── cmb_sample.csv
│
├── alembic/                        # 数据库迁移
├── docs/
│   ├── prd/
│   └── design/
├── .venv/
├── CLAUDE.md
├── requirements.txt
└── pyproject.toml
```
│
├── tests/
│   ├── test_csv_parser.py
│   ├── test_matching_service.py
│   ├── test_import_graph.py
│   └── fixtures/                   # 测试用 CSV 样本
│       ├── icbc_sample.csv
│       └── cmb_sample.csv
│
├── alembic/                        # 数据库迁移
├── docs/
│   ├── prd/
│   └── design/
├── .venv/
├── CLAUDE.md
├── requirements.txt
└── pyproject.toml
```

---

## 7. 依赖清单（requirements.txt 核心）

```
fastapi>=0.115.0
uvicorn[standard]>=0.30.0
sqlalchemy[asyncio]>=2.0.30
asyncpg>=0.29.0
alembic>=1.13.0
pydantic>=2.7.0
pydantic-settings>=2.3.0
langgraph>=0.2.0
langgraph-checkpoint-postgres>=2.0.0   # PostgreSQL checkpointer
openai>=1.50.0                          # DeepSeek (OpenAI 兼容 API)
rapidfuzz>=3.9.0
chardet>=5.2.0
python-multipart>=0.0.9                # FastAPI 文件上传
pyyaml>=6.0
httpx>=0.27.0                          # 测试用
pytest>=8.0.0
pytest-asyncio>=0.24.0
```

---

---
## 8. 部署架构

```
┌──────────────────┐     ┌──────────────────┐     ┌──────────────┐
│     Vercel       │     │     Render        │     │   Supabase   │
│  (静态前端)       │────►│  (Python API)     │────►│  (PostgreSQL) │
│                  │     │                   │     │              │
│  static/         │     │  FastAPI          │     │  免费 500MB  │
│  index.html      │     │  LangGraph        │     │  Decimal     │
│  batches.html    │     │  Services         │     │  JSONB       │
│  batch.html      │     │  LLM              │     │              │
│  review.html     │     │                   │     │              │
│  style.css       │     │  uvicorn          │     │              │
│                  │     │  PORT=8000        │     │              │
│  免费            │     │  免费 750h/月      │     │  免费         │
└──────────────────┘     └──────────────────┘     └──────────────┘
```

### 环境变量

| 变量 | 值 | 放哪 |
|------|-----|------|
| `DATABASE_URL` | Supabase 连接字符串 | Render |
| `DEEPSEEK_API_KEY` | DeepSeek API Key | Render |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | Render |
| `API_BASE_URL` | Render 服务 URL | Vercel (htmx 请求目标) |
| `CORS_ORIGINS` | Vercel 域名 | Render |

### htmx 跨域配置

```python
# main.py — FastAPI CORS 配置
from fastapi.middleware.cors import CORSMiddleware

app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://your-app.vercel.app"],
    allow_methods=["*"],
    allow_headers=["*"],
)
```

---

## 9. 风险与缓解

| 风险 | 缓解 |
|------|------|
| 大 CSV（> 10万行）OOM | 流式读取 + 分批提交，单批 1000 行 |
| LLM 列映射返回格式不稳定 | Pydantic 校验 LLM 输出，解析失败重试 1 次 |
| 中国银行 CSV 格式频繁变化 | 配置驱动，新增银行只加 YAML 不改代码 |
| PostgreSQL Decimal 序列化 | 自定义 JSONEncoder，Decimal → str |
| LangGraph interrupt 后 session 丢失 | PostgreSQL checkpointer 持久化状态 |
| Render 15 分钟无访问自动休眠 | 不做处理（Demo 可接受，下次请求自动唤醒 ~30s） |
| Supabase 连接池耗尽 | 使用 async_session_factory，每次请求新建 session |

---

## 10. 下一步：任务拆解（阶段 2 预告）

初步拆解（详细在阶段 2 展开）：

1. 项目骨架 + 数据库模型 + Alembic 迁移
2. 银行配置管理（CRUD + YAML 加载）
3. CSV 解析服务（编码检测 + 配置映射）
4. 导入流程（无 LangGraph，直接入库）
5. LLM 列映射兜底
6. LangGraph Import Graph（校验 + interrupt + resume）
7. 对账匹配引擎（4-pass cascade）
8. 前端页面（htmx 上传 + 列表 + 详情 + 审核）
9. 部署（Render + Supabase + Vercel）
10. 测试 + 文档
