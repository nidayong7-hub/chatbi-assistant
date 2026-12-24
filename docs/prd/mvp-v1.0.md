# ChatBI Assistant MVP v1.0 产品需求文档（PRD）

- **版本**：v1.0
- **日期**：2026-12-25
- **定位**：企业内部 BI 智能问数助手（Route B+）

## 一、目标与范围

让非技术业务人员可以用自然语言安全地查询企业内部受授权的业务指标，并让数据团队能够管理数据源、语义层口径、权限策略与问数质量评测。

### 本期包含（In Scope）
- 账号认证（短效 Access Token + HttpOnly Refresh Cookie）与 RBAC/ABAC 基础权限模型。
- 企业数据源接入管理（凭据 AES-256-GCM 加密存储、连接测试、元数据探测）。
- 业务人员上传 Excel/CSV 文件并在隔离 DuckDB 沙箱中问数。
- 轻量语义层管理（主题域、数据集、指标、维度、业务规则、黄金 SQL）。
- 数据治理（域级权限、行级权限 RLS、列级脱敏/隐藏 CLS）。
- 双轨 NL2SQL + `sqlglot` AST 安全网关 + SSE 流式对话（含澄清反问、查询解释、图表/表格结果、异步大查询任务）。
- 全链路审计（`query_traces`、`llm_egress_audits`）与反馈/黄金评测闭环。

### 本期不包含（Out of Scope）
- 写回业务数据库（严禁任何 DML/DDL）。
- 替代企业现有数仓 ETL/调度平台。
- 多租户公有云 SaaS 计费体系。

## 二、用户角色

| 角色 | 说明 | 典型权限 |
| :--- | :--- | :--- |
| `admin` | 系统与安全管理员 | 用户/角色、数据源、权限策略、全局审计与 DLP 配置 |
| `analyst` | 数据分析师 / 语义维护者 | 维护主题域、数据集、指标口径、业务规则、黄金 SQL 与评测集 |
| `viewer` | 业务问数用户 | 在授权主题域与 RLS/CLS 策略范围内发起自然语言问数、上传个人沙箱文件与提交反馈 |

## 三、里程碑规划（M1–M4）

| 里程碑 | 核心交付 | 验收标准 |
| :--- | :--- | :--- |
| **M1（基座与安全门禁）** | Monorepo 工程底座、PG16 完整 Schema 与迁移、认证/加密/日志脱敏、核心契约；紧随其后并行交付 `DataSourceConnector`、`sqlglot` `QueryGuardrail` 与 Next.js 前端骨架 | `ruff` / `mypy` / `pytest` 全绿；危险 SQL 拦截率 100%；无明文凭据泄漏 |
| **M2（语义层与双轨 NL2SQL）** | 语义层 CRUD、LLM Egress Gateway（L1/L2 DLP + 审计）、Track 1 `SemanticQuerySpec` 编译器、Track 2 受控 SQL、SSE 流式问数接口 | 端到端自然语言问数打通；澄清交互可用；出网审计完整落库 |
| **M3（文件沙箱与异步查询）** | Excel/CSV 上传与 DuckDB 沙箱、ARQ 异步大查询与结果轮询、前端图表渲染与历史会话 | 大查询不阻塞 Web 线程；Nginx SSE 无缓冲推送正常 |
| **M4（评测闭环与上线加固）** | `eval_datasets`/`eval_runs` 自动化回归评测、用户点赞/点踩反馈回流、压测与安全审计清单验收 | 黄金评测集通过率达标；高危安全项清零，具备内网试运行条件 |
