# ChatBI Assistant MVP v1.0 产品需求文档（PRD）

- **版本**：v1.1（精简权限与多租户隐身对齐）
- **日期**：2026-12-29
- **定位**：企业内部 BI 智能问数助手（Route B+，支持将来集团/SaaS 多租户扩展）

## 一、目标与范围

让非技术业务人员可以用自然语言安全地查询企业内部受授权的业务指标，并让数据团队能够管理数据源、语义层口径、权限策略与问数质量评测。

### 本期包含（In Scope）
- 账号认证（短效 Access Token + HttpOnly Refresh Cookie）与精简统一权限模型（单一权限源 `access_state`）。
- 多租户底层隔离底座（`tenants` 表、核心业务表 `tenant_id`、JWT `tid` 校验、`roles` 按租户隔离与 `super_admin` 跨租户 `X-Tenant-Id` 管理机制）；**单租户部署时自动隐身**（`tenant_count <= 1` 时前端自动隐藏「租户管理」菜单与顶部租户切换器，建立第 2 个租户后自动显现）。
- 企业数据源接入管理（凭据 AES-256-GCM 加密存储、连接测试、元数据探测）。
- 业务人员上传 Excel/CSV 文件并在隔离 DuckDB 沙箱中问数。
- 轻量语义层管理（主题域、数据集、指标、维度、业务规则、黄金 SQL）。
- 精简数据权限（按角色绑定数据集、平铺 AND 用户属性行级过滤 Fail-Closed、3 档列级保护 `allow` / `mask_partial` / `deny` 及新增列「待分类默认不可见」）。
- 双轨 NL2SQL + `sqlglot` AST 安全网关 + SSE 流式对话（含澄清反问、查询解释、图表/表格结果、异步大查询任务）。
- 全链路审计（`query_traces`、`llm_egress_audits`、`access_changes`）与反馈/黄金评测闭环。

### 本期不包含（Out of Scope）
- 写回业务数据库（严禁任何 DML/DDL）。
- 替代企业现有数仓 ETL/调度平台。
- 公有云 SaaS 商业计费与自助注册体系。

## 二、用户角色（3 档统一功能档位 + 平台超管）

| 角色 / 档位 | 作用域 | 说明与核心权限 |
| :--- | :--- | :--- |
| `super_admin` | 平台级 | 专职平台租户生命周期管理（`platform:manage_tenants`），不作为日常业务账号 |
| `admin`（企业管理员） | 租户级 | 本租户全部功能（用户/角色/属性/审计治理、数据源管理、语义层管理、`trace:view_dev`、`results:export`），默认可访问本租户全量业务数据集、浏览原始表（`explorer:browse_raw`）与未建模问数（`chat:unmodeled_query`）；查询全程审计，CLS 与 `no_egress` DLP 照常生效 |
| `analyst`（分析师） | 租户级 | 包含 `viewer` 全部能力 + 语义层查看与编辑（`semantic:read`、`semantic:manage`）+ 研发链路追踪（`trace:view_dev`） |
| `viewer`（业务用户） | 租户级 | 问数（`chat:ask`）、看板（`dashboard:read`）、已授权数据集浏览（`explorer:read_registered`）、上传本人 Excel/CSV（`files:upload`）、查看本人链路摘要（`trace:read`） |

租户管理员可自建业务角色（如「华东销售」），每个角色只包含三项配置：**功能档位（三选一）**、**导出开关（`can_export`）**、**数据集授权与行列规则**。同一用户在租户内可绑定多个角色（详见 [ADR-005](../adr/ADR-005-simplified-access-architecture.md)）。

## 三、里程碑规划（M1–M4）

| 里程碑 | 核心交付 | 验收标准 |
| :--- | :--- | :--- |
| **M1（基座与安全门禁）** | Monorepo 工程底座、PG16 完整 Schema 与迁移、认证/加密/日志脱敏、核心契约；紧随其后并行交付 `DataSourceConnector`、`sqlglot` `QueryGuardrail` 与 Next.js 前端骨架 | `ruff` / `mypy` / `pytest` 全绿；危险 SQL 拦截率 100%；无明文凭据泄漏 |
| **M2（语义层与双轨 NL2SQL）** | 语义层 CRUD、LLM Egress Gateway（L1/L2 DLP + 审计）、Track 1 `SemanticQuerySpec` 编译器、Track 2 受控 SQL、SSE 流式问数接口 | 端到端自然语言问数打通；澄清交互可用；出网审计完整落库 |
| **M3（文件沙箱与异步查询）** | Excel/CSV 上传与 DuckDB 沙箱、ARQ 异步大查询与结果轮询、前端图表渲染与历史会话 | 大查询不阻塞 Web 线程；Nginx SSE 无缓冲推送正常 |
| **M4（评测闭环与上线加固）** | `eval_datasets`/`eval_runs` 自动化回归评测、用户点赞/点踩反馈回流、压测与安全审计清单验收 | 黄金评测集通过率达标；高危安全项清零，具备内网试运行条件 |
