# ADR-004: 全量 SaaS 多租户架构（单租户归属 + 数据源/语义域隔离）

- **状态**：已采纳（Accepted）
- **日期**：2026-12-29
- **决策人**：ChatBI Assistant 架构团队

## 背景

系统原有用户体系（`users` / `roles` / `user_roles`）、数据源、语义层（`domains` / `datasets` / `metrics` / `dimensions` / `business_rules` / `golden_sqls`）、治理策略（`domain_permissions` / `rls_policies` / `cls_policies`）、对话与审计（`chat_sessions` / `query_traces` / `llm_egress_audits`）均为全局单租户设计。为了支持多组织 / 多客户 SaaS 化交付，需要引入清晰的租户边界与平台超管/租户管理员两级治理体系。

## 核心决策

1. **用户与租户绑定：单租户归属**
   - 新增根表 `tenants`，`users.tenant_id` 强外键绑定至 `tenants.id`（`NOT NULL`，`ON DELETE RESTRICT`）。
   - `users.username` 与 `users.email` 保持全局唯一，用户登录时**无需填写租户编码**，服务端自动识别归属租户。

2. **管理员分级与角色模板**
   - `roles` 保持为全局系统角色模板表，新增 `scope` 字段区分 `platform` 与 `tenant`。
   - 新增平台级角色 `super_admin`（`scope="platform"`），负责平台租户生命周期管理（`/api/v1/platform/tenants`），并可通过受控请求头 `X-Tenant-Id` 切换到目标租户上下文代管资源。
   - 现有 `admin` 收缩为**租户管理员**（`scope="tenant"`），仅能管理本租户内的用户、数据源、语义层、域权限、RLS/CLS 与审计 Trace，不可分配或修改 `super_admin` 角色，且严禁伪造 `X-Tenant-Id` 跨租户访问。

3. **全量 SaaS 资源隔离**
   - 所有核心租户业务表均携带 `tenant_id NOT NULL` 与租户级复合索引：
     - 认证：`users`、`refresh_tokens`
     - 数据源与文件：`datasources`（唯一约束改由 `(tenant_id, name)`）、`uploaded_files`
     - 语义层：`domains`（唯一约束改由 `(tenant_id, code)`）、`datasets`、`metrics`、`dimensions`、`dimension_value_entries`、`business_rules`、`golden_sqls`
     - 治理：`domain_permissions`、`rls_policies`、`cls_policies`
     - 对话、审计与评测：`chat_sessions`、`query_traces`、`llm_egress_audits`、`user_feedbacks`、`eval_datasets`（唯一约束改由 `(tenant_id, name)`）、`eval_runs`
   - 上传文件与 DuckDB 沙箱落盘路径引入租户目录层级 `{storage_root}/{tenant_id}/{owner_id}/`。
   - 跨租户按 ID 访问资源在 Repository 层统一过滤并返回 `404 Not Found`（防 UUID 枚举）。

4. **底层业务库隔离方式：按数据源/语义域隔离**
   - 不同租户配置各自的数据源或库表，`QueryGuardrail` 不强制向业务表注入 `tenant_id` RLS 谓词，继续保持只读校验、表/列白名单与租户内 RLS/CLS 策略执行。
   - 既有数据源凭据 AES-256-GCM AAD（`datasource:{datasource_id}`）保持不变，保障存量凭据无缝兼容。

5. **安全不变量**
   - 租户停用（`status="suspended"`）时立即吊销该租户全部 `refresh_tokens`，且在 `login` / `refresh` / 每次请求鉴权（`security_context`）校验 `tenant.status == "active"`，实现即时阻断。
   - `domain_permissions` / `rls_policies` / `cls_policies` 在 `subject_type="role"` 匹配时强制叠加 `tenant_id == effective_tenant_id`，杜绝全局角色跨租户越权。
   - 最后一名活跃管理员保护按租户维度统计（`count_active_admins(tenant_id)`）。

## 迁移策略

通过 Alembic `0012_multi_tenant.py` 采用 **Expand → Backfill → Contract** 方式无损升级：创建 `tenants` 表并初始化默认租户（`code="default"`、`id=00000000-0000-0000-0000-000000000001`），将存量数据全部回填至默认租户，随后收紧 `NOT NULL`、外键及租户内唯一约束。

后续在 `0013_simplify_access.py` 中进一步将 `roles` 表改造为按租户隔离（增加 `tenant_id` 与 `(tenant_id, name)` 唯一约束），并下线旧版 V1 治理表；详情见 [ADR-005](./ADR-005-simplified-access-architecture.md)。
