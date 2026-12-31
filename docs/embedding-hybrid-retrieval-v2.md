# 二期：本地优先 Embedding 混合检索（RRF）、全链路嵌套追踪与受限大模型辅助选表

> 本文仅提供安全配置、迁移回退与索引启用操作说明；**二期代码默认禁用外部 Embedding 外发（`EMBEDDING_PROVIDER=disabled`、`EMBEDDING_ALLOW_EXTERNAL=false`）**，合并前不会自动调用任何外部接口或回填演示库。

## 1. 架构与安全红线

1. **本地优先与外发授权分离**：
   - 支持 `disabled`（默认）、`local_openai_compatible`（Ollama `/v1`、TEI、vLLM 等）、`ollama`（原生 `/api/embed` 或 `/v1/embeddings`）、`siliconflow`（硅基流动国内站，可选）与 `openai_compatible`。
   - 非回环/非白名单地址默认判定为外部地址，**必须显式设置 `EMBEDDING_ALLOW_EXTERNAL=true` 才允许发起请求**；元数据地址（`169.254.169.254`、`metadata.google.internal`）及链路本地/保留 IP 始终拦截。
   - **凭据严格隔离**：`siliconflow` 仅从后端专用环境变量 `SILICONFLOW_API_KEY` 读取（不复用 `LLM_API_KEY`，也不混用 `EMBEDDING_API_KEY`），严禁写入前端、日志、追踪载荷或 Git 仓库。
2. **与现有 `vector(1536)` 隔离及严格维度校验**：
   - 现有 `datasets.embedding`、`metrics.embedding`、`golden_sqls.embedding` 仍保持 `vector(1536)` 可空原样，兼容全部历史数据。
   - 新增独立表 `semantic_embeddings`（PG 使用无固定维度 `vector` 列，SQLite 使用 `JSON`）与 `semantic_embedding_profiles`，**按 `(model_name, model_version, dimension)` 严格隔离**；PostgreSQL 向量召回通过 `MATERIALIZED` CTE 先过滤模型/版本/维度/状态及授权 ID，再执行 `<=>` 余弦距离排序，防止跨维度比较或越权召回。
   - **禁止静默截断或填充**：每次返回均校验条数、索引、有限浮点数、非零范数及精确维度；不匹配直接抛出 `EMBEDDING_DIMENSION_MISMATCH` 并回退文本检索。
   - **禁止伪造向量**：无配置、缺密钥、禁外发、索引未就绪、超时或维度异常时，一律回退关键词 + 模糊文本通道，并在响应及追踪 Span 中透出真实降级原因。
3. **合规出网与禁出网过滤**：
   - `no_egress` 业务域/数据集/指标/维度、敏感维度（`is_sensitive`）、CLS 受限列、`open_entity` 高基数词典值、未认证 Python 指标、未验证或草稿/废弃状态标准问答，均在索引与在线检索前严格过滤。
   - 外部 Embedding 发送前强制经过 `EnterpriseEgressDLP`（L1 脱敏与校验）；查询作用域为 `no_egress` 且目标为外部端点时直接跳过向量调用并标注 `NO_EGRESS_POLICY`。
4. **追踪脱敏**：
   - 后端 `audit/projection.py` 与前端 `normalizeAuditTraceDetail` 在普通业务视图下 fail-closed 剥离所有开发明细；即便在特权审计视图下也会强制清除 `embedding`、`query_embedding`、`vector`、`api_key`、`siliconflow_api_key`、`embedding_api_key` 等字段。

---

## 2. 安全配置示例

### 2.1 方案 A：本地 Embedding 服务（推荐，数据不出网）

```env
EMBEDDING_PROVIDER=local_openai_compatible
EMBEDDING_API_BASE_URL=http://127.0.0.1:11434/v1
EMBEDDING_MODEL=bge-m3
EMBEDDING_MODEL_VERSION=v1
EMBEDDING_DIM=1024
EMBEDDING_SEND_DIMENSIONS_PARAM=true
EMBEDDING_ALLOW_EXTERNAL=false
EMBEDDING_ALLOWED_LOCAL_HOSTS=["localhost","127.0.0.1","::1"]
EMBEDDING_TIMEOUT_SECONDS=10
EMBEDDING_BATCH_SIZE=32
EMBEDDING_MAX_RETRIES=1
```

若使用原生 Ollama `/api/embed` 接口：

```env
EMBEDDING_PROVIDER=ollama
EMBEDDING_API_BASE_URL=http://127.0.0.1:11434
EMBEDDING_MODEL=bge-m3
EMBEDDING_MODEL_VERSION=v1
EMBEDDING_DIM=1024
EMBEDDING_ALLOW_EXTERNAL=false
```

> 若 Embedding 部署在内网独立主机，需将其主机名/IP 显式加入 `EMBEDDING_ALLOWED_LOCAL_HOSTS`（JSON 数组），勿直接全局打开 `EMBEDDING_ALLOW_EXTERNAL=true`。

### 2.2 方案 B：硅基流动国内站（可选外发，须主人授权）

> 官方文档中 `Qwen/Qwen3-Embedding-4B` 未列出 `1536` 维，示例采用 `dimensions=1024` 并与现有 `vector(1536)` 彻底隔离。模型名、地址与维度均可通过环境变量调整，服务端会严格校验返回维度等于 `EMBEDDING_DIM`。

```env
EMBEDDING_PROVIDER=siliconflow
EMBEDDING_API_BASE_URL=https://api.siliconflow.cn/v1/embeddings
EMBEDDING_MODEL=Qwen/Qwen3-Embedding-4B
EMBEDDING_MODEL_VERSION=v1
EMBEDDING_DIM=1024
EMBEDDING_SEND_DIMENSIONS_PARAM=true
# 须显式授权后方可启用外发（默认 false）
EMBEDDING_ALLOW_EXTERNAL=true
# 仅从后端专用环境变量或密钥管理注入，严禁提交真实值或复用 LLM_API_KEY
SILICONFLOW_API_KEY=<从密钥管理注入，勿写入仓库>
EMBEDDING_TIMEOUT_SECONDS=10
EMBEDDING_BATCH_SIZE=32
EMBEDDING_MAX_RETRIES=1
```

### 2.3 两级检索与选表仲裁

未指定锚表或数据集时，先按租户、授权域、数据源和数据集范围筛选目录。核心词覆盖只使用表和字段元数据，二阶段在目录入围表内检索。独立旁路在授权范围内按已认证指标名称、同义词或已验证标准问答原句及变体做本地匹配，不使用向量分决定直通资格。

在开发者追踪中，表目录的 `fused_score` 记录原始检索融合分。存在核心词命中时，`score` 按覆盖率 72%、表名或别名匹配度 22%、融合分 6% 加权。弱向量单独命中时，融合分对综合分贡献为零。无核心词时不奖励覆盖率。二阶段候选的 `total_score` 仍为原有六项评分，最终选择由仲裁结论解释。

| 档位 | 决策 |
| --- | --- |
| 1 | 精确绑定的认证指标或已验证标准问答优先，须与明确业务实体相容。 |
| 2 | 保留覆盖核心实体的表。地市、时间、未绑定规则或弱向量不能独立决定选表。 |
| 3 | 核心词覆盖相同时先比较有效语义证据，再比较主表角色和名称匹配度。双实体问题允许关系表凭更完整的覆盖入选。 |
| 4 | 实体与业务口径互斥且置信度差小于 `TABLE_ARBITRATION_CONFLICT_MARGIN`（默认 0.10）时返回授权范围内的澄清选项。证据并列或仅部分覆盖也需要确认。 |

已建模表缺乏可靠指标或标准问答时，保留数据集身份和 RLS/CLS，使用明确允许的字段、注释和适用业务规则进行 Track 2 受控规划。新增或未分类字段对所有角色默认拒绝。若数据集未开启 `allow_track2_sql`、禁止出网、无授权字段或模型不可用，返回澄清。该路径不调用未建模表冷启动。所有生成的查询须通过单表 AST 校验、列白名单和行级权限改写。

### 2.4 受限大模型辅助选表配置

```env
TABLE_SELECTOR_LLM_ENABLED=true
TABLE_SELECTOR_LLM_MARGIN=0.10
TABLE_SELECTOR_LLM_MIN_SCORE=0.15
TABLE_SELECTOR_LLM_MAX_CANDIDATES=5
TABLE_SELECTOR_LLM_MIN_CONFIDENCE=0.70
```

两级仲裁没有给出结论时，仅当**同时满足**以下全部条件才触发辅助选表（简单问题始终 `0` 次新增选表 LLM 调用）：
- 无显式锚表（`anchored_table`）、无 `dataset_ref`、无显式/会话 `dataset_id`；
- 经权限与启停前置过滤后至少 2 张候选表得分 `>= TABLE_SELECTOR_LLM_MIN_SCORE`；
- 前两名综合分差 `<= max(0.06, TABLE_SELECTOR_LLM_MARGIN)`；
- 查询结构属于复杂查询（多维度线索、时间+维度+筛选/粒度、分析对比词、长多意图或时间粒度歧义）；
- 候选表均未命中本地 `open_entity` 且所属域/表/数据源均非 `no_egress`；
- 模型可用且未超出 `MAX_LLM_CALLS_PER_ASK`。

LLM 输出严格校验 `decision`、`confidence >= TABLE_SELECTOR_LLM_MIN_CONFIDENCE` 且 `selected_dataset_code` 必须属于传入候选白名单；越界、低置信度或要求澄清时一律回退至澄清卡片，显式锚表与表内指标口径歧义仍优先。

---

## 3. 数据库迁移与回退（`0008_semantic_embeddings`）

在目标环境执行前先备份数据库：

```bash
cd backend
# 升级（基于 0007_dimension_modes 新增 semantic_embedding_profiles 与 semantic_embeddings）
alembic upgrade head

# 核对版本
alembic current

# 如需回退（仅删除新表及索引，不影响原有 datasets/metrics/golden_sqls 的 vector(1536)）
alembic downgrade 0007_dimension_modes
```

---

## 4. 索引启用、增量更新与模型切换流程

所有索引命令均为手动/管理接口触发，**应用启动与迁移期间不会自动回填或外发**：

```bash
cd backend

# 1. 查看配置、授权状态与索引覆盖度（不会泄露密钥或原始向量）
python -m app.modules.semantic.embeddings.cli status

# 2. 预演初次建索引（不调用 Embedding API，不写入数据库）
python -m app.modules.semantic.embeddings.cli sync --mode build --dry-run

# 3. 初次建索引（仅建议在本地/已获外发授权后执行）
python -m app.modules.semantic.embeddings.cli sync --mode build

# 4. 可重复的增量更新（内容哈希未变且 status=ready 的资产直接跳过，0 次额外调用）
python -m app.modules.semantic.embeddings.cli sync --mode incremental

# 5. 切换模型、版本或维度后隔离重建（保留旧 profile 隔离；加 --deactivate-others 停用旧 profile）
python -m app.modules.semantic.embeddings.cli sync --mode rebuild --deactivate-others
```

对应管理员 HTTP 接口（需 `admin` 角色）：
- `GET /api/v1/semantic/embeddings/status`
- `POST /api/v1/semantic/embeddings/sync`（`mode: "incremental" | "build" | "rebuild"`, `domain_id`, `dry_run`, `deactivate_other_profiles`）
- `POST /api/v1/semantic/embeddings/invalidate`（指定 `entity_type`、`entity_id`、`delete_rows`）

资产停用、删除、设为 `no_egress` 或变更元数据时，`SemanticService` 与 YAML 导入会自动将对应向量置为 `invalidated`（清空向量值）或 `stale`（在线检索仅使用 `status='ready'`），防止脏向量参与召回。

---

## 5. 三路混合检索与 RRF 融合说明

- **前置过滤先行**：业务域、RBAC、数据源可访问性与启停状态、实体启停、已验证标准问答及禁出网策略均在各路打分与向量调用前完成。
- **按类型独立配额召回**：`dataset`、`metric`、`dimension`、`business_rule`、`golden_sql` 分别分配 Top-K，避免单一类型挤压规则或标准问答。
- **三路融合与 RRF**：关键词（`lexical_bigram`）、模糊文本（PG `pg_trgm` / 可移植 trigram）与真实向量（PG `pgvector` / 余弦相似度）各自按门槛（`0.15` / `0.22` / `0.28`）取 Top-K 后，经 `RRF (k=60, w={keyword:1.0, fuzzy:0.75, vector:1.0})` 去重融合，并在 `[0, 1]` 量纲上结合峰值信号校准以兼容一期选表阈值；最后执行透明业务重排（认证指标 `+0.04`、废弃指标 `-0.12`、含结构化 `spec_json` 的已验证标准问答 `+0.03`、命中热度最高 `+0.02`、强制规则 `+0.03`）。
- **嵌套追踪 Span**：`retrieve` 下嵌套 `retrieve_channel`（`keyword` / `fuzzy` / `vector`）与 `retrieve_fusion`；`table_selection` 下按需嵌套 `table_selection_llm`。

---

## 6. 风险与未验证项（须在启用前由对应岗位完成）

1. **未调用真实外部/本地 Embedding 服务**：硅基流动 `https://api.siliconflow.cn/v1/embeddings`（`Qwen/Qwen3-Embedding-4B`, `dimensions=1024`）及本地 Ollama/TEI 均为 `httpx.MockTransport` 模拟验证，真实接口兼容性、限流与延时待授权环境实测。
2. **未在真实 PostgreSQL 16 (`pgvector` + `pg_trgm`) 上执行迁移与查询**：无固定维度 `vector` 列、`MATERIALIZED` CTE 余弦距离 `<=>` 及 `alembic upgrade/downgrade` 的 PG 实库路径待测试环境验证；大数据量场景需按需为目标固定维度建表达索引（如部分 HNSW 索引）。
3. **未与运行中 3010/8010 服务及演示库联调**：本次在隔离基线副本完成开发与单测，未改动本地 `.env`、演示库与运行服务。
4. **阈值与权重待评测集校准**：RRF 权重、通道准入门槛、`TABLE_SELECTOR_LLM_MARGIN=0.10`、`TABLE_SELECTOR_LLM_MIN_CONFIDENCE=0.70` 与复杂查询判定规则为初版启发式值，后续建议由 `问数评测QA` 在真实问数评测集上评估召回率、选表准确率与过度澄清率。
5. **生产网络层隔离**：应用层已做 URL 与 IP 静态分类及元数据地址拦截，但仍建议生产部署叠加出口防火墙 / DNS 白名单（防范 DNS 重绑定），尤其在开启 `EMBEDDING_ALLOW_EXTERNAL=true` 时。
