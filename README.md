# ChatBI Assistant

企业内部 BI 智能问数助手（Route B+ 架构）。面向业务人员与数据分析师提供可审计、可治理、带行/列级权限保护的自然语言查数体验。

## 核心架构概览

项目采用 **应用私有化部署 + 外部商用大模型 API（受内网 Egress DLP 网关保护）** 的 Route B+ 混合架构：

| 组件 | 定位与职责 | 明确边界 |
| :--- | :--- | :--- |
| **PostgreSQL 16 (`pgvector` + `pg_trgm`)** | 唯一主业务库：存储数据源元信息、语义层、RBAC/ABAC/RLS/CLS 策略、对话会话、审计 Trace、LLM 出网审计与评测集 | **不**复制企业数仓业务明细数据 |
| **统一 `DataSourceConnector` SPI** | 业务查数直连企业数据源（MySQL、PostgreSQL、ClickHouse、StarRocks、Doris 等），支持 Sync + Async 双模式 | 仅使用只读账号；凭据经 AES-256-GCM 加密存储 |
| **`sqlglot` AST 安全网关** | 对所有待执行 SQL 做 AST 级解析、只读白名单校验、禁用危险函数/语句、强制注入 RLS/CLS 与 `LIMIT`、多方言转译 | 禁止正则拼接式鉴权与绕过 |
| **DuckDB 隔离文件沙箱** | 仅用于托管业务人员上传的 Excel / CSV 静态文件，按工作区隔离运行 | 不作为企业主元数据库或在线交易库 |
| **Redis 7 + ARQ** | 短期缓存、限流计数、异步大查询任务队列与状态轮询 | 不持久化核心业务状态 |
| **LLM Egress Gateway** | 内网出网防泄漏边界：执行三级 DLP 校验、脱敏与出网审计 | 默认禁止原始业务明细行离开企业内网 |

双轨 NL2SQL 设计详见 [ADR-003](docs/adr/ADR-003-dual-track-nl2sql.md)：
- **Track 1（优先）**：大模型生成强类型 `SemanticQuerySpec` JSON → 由后端编译器确定性生成方言 SQL。
- **Track 2（兜底）**：在白名单语义视图与受控 schema 上生成 SQL → 经 `sqlglot` AST 安全网关校验与改写后执行。

Track 1 的 Python 指标配置、试跑与认证、TopN、同比环比和占比示例见[单表计算指南](docs/single-table-wave2.md)。

维度的分型、采样、同步、冲突治理和重算协议见[维度配置指南](docs/dimension-modes.md)。

## 目录结构

```text
chatbi-assistant/
├── .env.example                 # 环境变量模板（仅占位符，严禁提交真实密钥）
├── Makefile                     # 常用开发、迁移与质量检查命令
├── deploy/
│   ├── docker-compose.yml       # PG16(pgvector) / Redis7 / backend / worker / frontend / nginx
│   ├── Dockerfile.backend       # Python 3.12 后端镜像
│   ├── Dockerfile.frontend      # Next.js 前端镜像（骨架）
│   └── nginx/default.conf       # 反向代理与 SSE 无缓冲配置
├── docs/
│   ├── adr/
│   │   ├── ADR-001-route-b-plus-architecture.md
│   │   ├── ADR-002-egress-dlp-boundary.md
│   │   └── ADR-003-dual-track-nl2sql.md
│   └── prd/
│       └── mvp-v1.0.md
└── backend/
    ├── pyproject.toml           # 依赖、Ruff、Mypy、Pytest 配置
    ├── alembic.ini
    ├── alembic/                 # PostgreSQL 初始迁移（含 pgvector / pg_trgm 扩展）
    ├── app/
    │   ├── main.py              # FastAPI 入口、RFC 7807 错误处理、探针、路由挂载
    │   ├── core/                # config / errors / logging(脱敏) / crypto(AES-256-GCM) / security
    │   ├── db/                  # AsyncEngine / Session / Base Mixin / 完整 ORM 模型
    │   └── modules/
    │       ├── auth/            # 已实现：Router -> Service -> Repository + RBAC + SecurityContext
    │       ├── datasources/     # 契约：DataSourceConnector Protocol（待实现）
    │       ├── query_guard/     # 契约：QueryGuardrail / UserSecurityContext（待实现）
    │       ├── llm_gateway/     # 契约：EgressDLP / SanitizedEgressPayload（待实现）
    │       ├── nl2sql/          # 契约：SemanticQuerySpec / SSE 事件模型（待实现）
    │       ├── files/           # 骨架：DuckDB Excel/CSV 沙箱
    │       ├── semantic/        # 骨架：语义层管理
    │       ├── governance/      # 骨架：权限策略管理
    │       ├── chat/            # 骨架：会话与流式问答
    │       ├── audit/           # 骨架：查询 Trace 与出网审计
    │       ├── eval/            # 骨架：反馈与评测集
    │       └── worker/          # 骨架：ARQ 异步任务
    └── tests/                   # 无需外部 PG/Redis 即可本地运行的单测与 API 集成测试
```

## 快速开始

### 1. 准备环境变量

```bash
cp .env.example .env
# 按 .env.example 中的说明生成 JWT_SECRET_KEY 与 CREDENTIALS_MASTER_KEY
```

### 2. 启动本地依赖（可选，联调迁移与 PG 时使用）

```bash
make dev-infra
```

### 3. 安装后端依赖并运行质量门禁

推荐使用 [`uv`](https://docs.astral.sh/uv/)（Python 3.12）：

```bash
cd backend
uv venv --python 3.12 .venv
source .venv/bin/activate
uv pip install -e ".[dev]"
```

运行测试与静态检查（测试使用内存 SQLite 适配，无需外部 PostgreSQL/Redis）：

```bash
# 回到仓库根目录
make lint
make typecheck
make test
```

### 4. 执行迁移与启动服务

```bash
make migrate
make backend-dev
```

探针地址：
- 存活探针：`GET http://localhost:8000/health`
- 就绪探针：`GET http://localhost:8000/ready`
- OpenAPI 文档：`GET http://localhost:8000/docs`（非生产环境默认开启）

## 安全红线

1. 数据源密码/连接串必须使用 `AES-256-GCM` 加密落库，响应与日志严禁打印明文凭据。
2. 认证使用短效 `Bearer` Access Token + `HttpOnly` Refresh Cookie，禁止通过 URL Query 传递 Token。
3. 所有业务模块遵循 `Router -> Service -> Repository` 分层，Service 不直接依赖 FastAPI HTTP 对象。
