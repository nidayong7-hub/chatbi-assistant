# ADR-005: 精简统一权限架构（单一权限源 + 3 档角色 + 多租户隐身）

- **状态**：已采纳（Accepted）
- **日期**：2026-12-29
- **替代**：`docs/access-v2.md`（V2.0 组织树与复杂条件组）及 V1 治理表（`domain_permissions` / `rls_policies` / `cls_policies`）
- **迁移**：`backend/alembic/versions/0013_simplify_access.py`（衔接 `0012_multi_tenant.py`）

## 背景

在先后演进 V1 治理表与 V2 访问控制后，系统同时存在两套权限源（V1 DB 表 + V2 `access_state`）、5+ 个重叠角色与历史别名、组织树（主组织/兼职/下级树）、12×10 允许/禁止条件组以及整数据集 `binding` 失效机制，导致配置心智负担高、前后端权限判断不一致且 `roles.name` 全局唯一阻碍跨租户同名业务角色创建。

## 核心决策

### 1. 多租户保留底座 + 单租户自动隐身 + 角色按租户隔离
- 保留 `tenants` 表、业务表 `tenant_id`、JWT `tid` 校验与 `super_admin` 跨租户 `X-Tenant-Id` 管理机制。
- 当有效租户数（`status != "archived"`）`<= 1` 时，后端 `/auth/me`、`/auth/login`、`/auth/refresh`、`/auth/me/permissions` 返回 `tenant_count` 与 `multi_tenant_enabled: false`，前端自动隐藏「租户管理」（`/tenants`）侧栏菜单与顶部租户切换器；建立第 2 个租户后自动显现。
- `roles` 表增加 `tenant_id`（`NOT NULL`，外键指向 `tenants.id`），用 `(tenant_id, name)` 唯一约束替代全局唯一 `name`，允许不同租户各自创建同名业务角色（如「华东销售」）。
- `super_admin` 专职平台租户管理（`platform:manage_tenants`），不作为日常业务账号。

### 2. 下线旧版 V1，全系统只留一套权限源
- `0013_simplify_access.py` 删除 `domain_permissions`、`rls_policies`、`cls_policies` 三张表与 `users.attributes_json` 列，清理 `data_steward` / `developer` / `engineer` / `security_auditor` / `auditor` / `superadmin` / `owner` 等历史冗余角色。
- 移除 `backend/app/modules/governance/` 与 `frontend/src/components/governance/*`。
- 全系统统一以 `access_state.config`（按租户版本化 JSON）+ `access_changes`（审计日志）为唯一权限源。

### 3. 统一角色模型：3 个功能档位 + 导出开关 + 业务角色
- **`viewer`（业务用户）**：`chat:ask`、`dashboard:read`、`explorer:read_registered`、`files:upload`、`trace:read`。
- **`analyst`（分析师）**：`viewer` 全部 + `semantic:read`、`semantic:manage`、`trace:view_dev`。
- **`admin`（企业管理员）**：`analyst` 全部 + `results:export`、`governance:manage`、`datasources:manage`、`explorer:browse_raw`、`chat:unmodeled_query`。默认可访问本租户全量业务数据集，但查询全程审计，且 CLS 与 `no_egress` DLP 出网门禁绝不绕过。
- 自定义业务角色（租户内创建）只包含三项：**功能档位（三选一）**、**`can_export` 导出开关**、**数据集授权与行列规则**。

### 4. 行级过滤（RLS）：只留多值用户属性 + Fail-Closed
- 彻底移除组织树（`organizations` / `parent` / `primary` / `tree`）。
- 行过滤值唯一来源为多值用户属性（`values: dict[str, list[str]]`），保留 `sync_member_attributes()` 钩子便于将来对接 OIDC 自动同步。
- 每个 `(角色, 数据集)` 策略二选一：
  - `all_rows`（全部行）；
  - `by_attributes`（平铺条件列表，条件间统一为 **AND**）。
- 缺属性严格 Fail-Closed：若规则依赖某属性而用户缺少或为空，该角色在此数据集上返回 **0 行**（绝不跳过过滤条件）。

### 5. 列级保护（CLS）与表结构漂移
- 保持 3 档：`allow`（可见）、`mask_partial`（部分脱敏）、`deny`（不可见）。
- 移除整数据集 `binding` SHA-256 失效机制：表结构新增列时已有列规则继续生效；新增/未分类列自动标记为「待分类」并默认按 **`deny`（不可见）** 处理。

### 6. 多角色合并语义
同一用户在租户内绑定多个角色时：
- **功能档位**：取最高档（`admin > analyst > viewer`）。
- **导出开关**：任一角色开启（或 `admin` 档）即允许导出。
- **可见数据集**：取并集（`admin` 默认含本租户全量数据集）。
- **同数据集行规则**：取并集（**OR** 合并；任一角色为 `all_rows` 则看全部；若角色 A 缺属性得 0 行而角色 B 有效看华南，则并集看华南；若全部授权角色均缺属性，则返回 `mode="empty"` 即 `1 = 0` / 0 行）。
- **同数据集列规则**：取最严一档（`deny > mask_partial > allow`）。

### 7. 门禁统一与前端收口
- 后端路由与服务统一通过 `require_operation(...)` 与 `ctx.permits(...)` 校验权限串；`trace:view_dev` 前后端一致（由后端能力列表下发，前端不再维护不一致角色白名单）。
- 前端 `AccessConsole` 精简为 4 个标签页：`用户`、`角色与数据权限`、`用户属性`、`审计日志`；「权限预览」改为用户/角色内弹窗；移除侧栏重复的「审计日志」菜单项（旧路径 `/governance` 自动重定向至 `/users?tab=audit`）。

## 安全不变量
`no_egress` / `egress_dlp_level` 出网门禁、`sqlglot` AST 安全网关、JWT + Refresh Token 轮换与即时撤销、操作自改保护（`SELF_CHANGE`）与乐观锁并发控制（`AccessState.revision`）全部保持不变。
