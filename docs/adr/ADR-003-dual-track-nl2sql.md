# ADR-003: 双轨 NL2SQL 架构（Track 1 结构化意图编译 vs Track 2 受控 SQL）

- **状态**：已采纳（Accepted）
- **日期**：2026-12-25
- **决策人**：ChatBI Assistant 架构团队

## 背景

单纯让大模型直接生成 SQL 存在口径漂移、方言语法错误、权限注入困难和难以回归评测等问题；而完全依赖结构化 DSL 又难以覆盖复杂多表关联、窗口函数与临时探索分析需求。

## 决策

采用 **双轨 NL2SQL** 架构，共享统一的 `sqlglot` AST 安全网关作为最终执行门禁：

1. **Track 1 — 结构化查询意图编译（默认优先）**
   - 大模型仅输出强类型 `SemanticQuerySpec` JSON（严格 Pydantic v2 Schema，`extra="forbid"`）。
   - 引用语义层已定义的 `dataset`、`metrics`、`dimensions`、`filters`、`time_range`、`order_by` 与 `limit`。
   - 由后端确定性编译器根据目标数据源方言（PostgreSQL / MySQL / ClickHouse / DuckDB 等）生成 SQL，再经过 `QueryGuardrail` 复核执行。
   - **优势**：指标口径 100% 一致、无 SQL 注入面、方言转译稳定、易做澄清反问（`clarification`）。

2. **Track 2 — 受控 SQL 生成（复杂分析兜底）**
   - 当 `SemanticQuerySpec` 无法表达问题（如复杂 CTE、窗口排名、跨表探索）且数据集允许 Track 2 时触发。
   - 仅向模型暴露受授权的白名单语义视图与精简 Schema + 相似 `golden_sqls` 少样本。
   - 生成的 SQL 必须经过 `sqlglot` AST 级解析、只读语句白名单、危险函数黑名单、表/列权限校验、强制注入 RLS/CLS 条件及 `LIMIT` 改写后才可提交执行。

## 路由与回退策略

- 若问题模糊或缺少关键维度/时间口径，优先推送 `clarification` SSE 事件向用户确认，不猜测执行。
- Track 1 编译器或执行前校验失败且符合条件时，记录 `query_traces` 并按策略回退或提示用户调整问法。
- 无论 Track 1 还是 Track 2，**最终执行的每条 SQL 都必须通过 `QueryGuardrail`**，不存在免检通道。

## 后果

- **收益**：高频报表/指标问答获得高准确率与口径稳定性，同时保留长尾复杂分析能力。
- **代价**：需要维护 `SemanticQuerySpec` Schema 与方言编译器，并在评测集（`eval_datasets`）中同时覆盖两条轨道的准确率与拦截率回归。
