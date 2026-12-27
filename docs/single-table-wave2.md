# 单表计算指标与 Track 1 重算

## 上线准备

- 后端按 `backend/pyproject.toml` 更新依赖，并在 `backend` 目录运行 `alembic upgrade head`。迁移 0006 将已有指标标记为 SQL。
- Linux 运行环境需要 `libseccomp.so.2`，仓库后端镜像已安装 `libseccomp2`。macOS 使用系统 Sandbox。系统隔离不可用时阻断执行。
- 前端构建时设置 `NEXT_PUBLIC_USE_MOCK=false`。纯前端演示模式只能暂存草稿。两种样例试跑都在后端执行。
- 进入语义层管理，选择主题域，在指标管理中新建或编辑指标。选择已登记物理列的数据集，切换到 Python 计算。试跑和保存要求域管理权限，认证要求管理员权限。

## Python 配置与试跑

`POST /api/v1/semantic/metrics` 保留原有 SQL 契约。Python 指标传 `compute_mode="python"`，省略 `expression_sql`，并在 `python_config` 里填写以下字段。

| 字段 | 规则 |
| --- | --- |
| python_source_type / python_template_id | 当前为 custom / null。template 预留，未注册模板拒绝执行 |
| code | 单个计算函数，最多 12000 个字符 |
| dependencies | 所需的物理列名数组，至少一列 |
| pre_filter | 可选，单个条件表达式，允许使用已登记列、常量、比较与布尔运算 |
| pre_aggregate | 可选，从依赖列到 sum、avg、min、max、count 的映射。其他依赖列按原值参与分组 |
| scope | 默认 group。table 用于整表计算 |
| max_input_rows | 默认 50000，允许 1 到 99999 |

`group` 使用 `def compute(df, params) -> float | int | None`，每组接收一个 DataFrame，无分组时调用一次。`table` 使用 `def compute_table(df, group_cols, params) -> pd.DataFrame`，返回列顺序必须为全部分组列、`value`，每组恰好一行。无分组时返回单行单列 `value`。参数 params 当前为空字典。非有限浮点结果转为空值。

仅开放 math、numpy（np）、pandas（pd）的部分计算接口，具体见 `python_metrics/config.py`。未安装 SciPy。脚本不能读写文件、访问网络或动态导入模块。每次计算限时 5 秒，子进程常驻内存上限 512 MiB，Linux 另限地址空间 1 GiB。序列化输入最多 32 MiB。

`POST /api/v1/semantic/metrics/trial` 接收 `dataset_id`、`code`、`python_config`、可选物理分组列 `group_cols` 和 `mode`。选择 `mock` 时用 `rows` 传最多 1000 个 JSON 对象，每行包含分组列与依赖列，模拟 SQL 处理后的输入。选择 `real` 时由后端对目标表执行受控查询。两种模式都验证生成的取数 SQL，只有真实模式访问数据源。试跑必须有输入，返回状态、耗时、行数和最多 20 组结果。

服务器保存最近一次成功试跑的配置指纹，绑定数据集、来源、指标编码及全部 Python 配置。试跑记录不保存样例数据。已认证的 Python 配置变更保留历史快照并回到草稿。导入 Python YAML 先校验脚本，落为草稿并清除同名试跑记录。

## 确定性查询

以下示例使用已有销售演示数据集。将实际的 `SemanticQuerySpec` 直接提交到 `POST /api/v1/chat/recompute`，修改 `filters` 时保留其他字段即可。该接口不调用 LLM。

```json
{
  "dataset": "dws_sales_orders",
  "metrics": ["gmv"],
  "dimensions": ["city"],
  "time_range": {"column": "pay_date", "relative": "last_month"},
  "filters": [],
  "comparisons": ["yoy", "mom"],
  "share": true,
  "order_by": [{"field": "gmv_share", "direction": "desc"}],
  "top_n": 5
}
```

- `top_n` 取代普通 limit，缺省按第一指标降序，分组列升序打破并列。可排序已选字段和派生列。
- 同比和环比分别将完整时间范围回移 12 个月和 1 个月。按月或日分组时按日期对齐。基期缺失或为零则返回 null。增长率为（本期值 − 基期值）÷ 基期值。
- 占比按当前过滤后、TopN 前的全部分组指标之和计算。原始结果列 `_yoy`、`_mom`、`_share` 为小数比率，重算接口兼容行的对应字段为百分数。
- 普通 SQL 排名和占比在数据库完成。比较期与 Python 混查逐条编译单表 SQL，全部先通过 RLS/CLS 安全网关，再按分组键合并和排序。Python 输入逐指标、逐期间探测上限加一行，SQL 分组中间结果最多 99999 行。任何输入超限或连接器报告截断都会阻断结果。最终展示继续受数据源输出上限约束。
- 审计中的 `PYTHON_COMPUTE` 只记录作用域、期间、输入行数、耗时与状态或错误码。受保护筛选值及无开发追踪权限的会话延续原有 Spec 隐藏策略。可见 Spec 的实时结果卡提供筛选重算入口。
