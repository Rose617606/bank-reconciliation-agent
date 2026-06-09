# 银行对账 Agent (Bank Reconciliation Agent)

LangGraph + FastAPI + htmx 构建的银行对账自动化系统，展示财务领域工程能力。

## 架构

```
static/ (htmx + HTML) → FastAPI (Render) → PostgreSQL (Supabase)
        前端               后端 API              数据库
```

## 核心能力

| 模块 | 说明 |
|------|------|
| CSV 解析 | 编码检测 (chardet) + YAML 配置化列映射 + 金额清洗 |
| 银行适配 | 工商银行 (GBK/借貸分列)、招商银行 (UTF-8/借贷标志)、中国银行 (UTF-8/借貸分列) |
| LLM 兜底 | 配置匹配失败时，DeepSeek 自动推断 CSV 列映射 |
| 对账引擎 | 4-pass 级联：精确匹配 → 容差匹配 → 模糊匹配 → 1:N 聚合 |
| HITL 审核 | LangGraph interrupt/resume，人工确认异常数据 |
| 审计追溯 | JSONB raw_row 保留原始数据，完整操作审计 |

## 快速启动

```bash
# 安装依赖
pip install -e ".[dev]"

# 配置环境变量
cp .env.example .env
# 编辑 .env 填入 DATABASE_URL、LLM_API_KEY 等

# 运行数据库迁移
alembic upgrade head

# 同步银行配置
curl -X POST http://localhost:8000/api/v1/banks/sync

# 启动开发服务器
uvicorn main:app --reload --port 8000
```

## API 端点

### 银行配置
| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/v1/banks` | 银行列表 |
| POST | `/api/v1/banks/sync` | 从 YAML 同步配置 |
| GET/PUT/DELETE | `/api/v1/banks/{name}` | 银行 CRUD |

### 导入
| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/v1/import/upload` | 上传 CSV |
| GET | `/api/v1/import/batches` | 批次列表 |
| GET | `/api/v1/import/batches/{id}/errors` | 异常详情 |

## 测试

```bash
pytest tests/ -v        # 91 个测试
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
