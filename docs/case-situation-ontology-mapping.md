# 公安案件态势 56 个本体映射与模拟口径说明

> **合规与脱敏声明**：本文档仅按顺序编号（01–56）记录公安案件态势参考本体的业务抽象名称、标准编码分类及本地 PG16 模拟库（`chatbi_case_situation_biz`）物理映射关系。**原参考文件、内部平台 ID（领域/本体/模块/能力标识）、源物理库表名、真实个人信息及任何凭证均未入库、未提交、未外传。**

---

## 一、总体映射统计

| 分类前缀 | 语义说明 | 本体数量 | 参考元数据 `haveTable=true` | 本地落地策略 |
|---|---|---:|---:|---|
| `ENTITY` | 业务主体实体（含子类型） | 26 | 6 | 实体主表 / 子类型扩展表（其中 `ENTITY` 顶层抽象不建表） |
| `ABSCIF` | 抽象接口与统一分类层 | 9 | 5 | 5 个合并至对应统一实体/关系表（保留溯源字段），`ABSCIF` 顶层不建表，`ABSCIF_REL_CONTACT_MULTI` 独立建补充表 |
| `BEH` | 行为与轨迹订单 | 8 | 4 | 实体化行为表（`BEH_LOCATION` 为抽象父类由 `beh_mobile_location` 承接） |
| `REL` | 实体间业务关系 | 11 | 1 | 11 张核心关系表（合计精确 **100,000** 行） |
| `BEHAVIOR` | 行为顶层抽象类 | 1 | 0 | 抽象顶层父类，不建物理表 |
| `RELATION` | 关系顶层抽象类 | 1 | 0 | 抽象顶层父类，不建物理表 |
| **合计** | — | **56** | **16** | **44 张物理表 + 6 张分析宽表视图 = 50 个可浏览中文对象** |

---

## 二、56 个本体逐项编号映射清单（01–56）

| 编号 | 分类 | 本体编码 | 中文名称 | `haveTable` | 目标物理表 / 视图 | 映射方式 | 本体缺口 / 模拟口径说明 |
|---:|---|---|---|:---:|---|---|---|
| 01 | REL | `REL_CLUE_CASE` | 线索和案件关系 | 否 | `rel_clue_case` | 实体化关系表 | 补充 `link_source`；注入重复关联与 6,286 条（34.92%）孤立线索，供去重破案率验证 |
| 02 | REL | `REL_GANG_PERSON` | 团伙成员关系 | 否 | `rel_gang_person` | 实体化关系表 | 补充 `member_role`、`join_date` |
| 03 | ENTITY | `ENTITY_MOBILE` | 手机号 | 否 | `entity_mobile` | 实体化主表 | 全虚构号段 `120` 开头（11 位），避免与真实号码冲突 |
| 04 | BEH | `BEH_MOBILE_INPUT_METHOD` | 手机号输入法行为 | 否 | `beh_mobile_input_method` | 实体化行为表 | 内容全部为“模拟检索词_”虚构短语 |
| 05 | ENTITY | `ENTITY_SUSPECT_MOBILE` | 嫌疑手机号 | 否 | `entity_suspect_mobile` | 子类型扩展表 | 继承 `entity_mobile`，补充 `mark_date` |
| 06 | ABSCIF | `ABSCIF_ENTITY_ACCOUNT` | 网络账号_接口 | 是 | `entity_account` | 合并至统一表 | 保留 `data_source_code`/`resource_id`/`original_data_id`/`data_time`；**不存储密码字段** |
| 07 | ENTITY | `ENTITY_CLUE` | 线索 | 否 | `entity_clue` | 实体化主表 | 增加 `is_model_clue` 便于区分建模线索子集 |
| 08 | ABSCIF | `ABSCIF_ENTITY_MOBILE` | 手机号_接口 | 是 | `entity_mobile` | 合并至统一表 | 保留溯源字段 |
| 09 | BEH | `BEH_LOCATION` | 位置轨迹 | 否 | `beh_mobile_location` | 抽象父类（由子表承接） | 不单独建表，坐标字段由 `beh_mobile_location` 承接 |
| 10 | ENTITY | `ENTITY_ORGANIZATION` | 组织 | 否 | `entity_organization` | 实体化主表（缺口补齐） | **本体缺口**：原本体无任何直接属性；模拟补齐 `gang_id`/`gang_name`/`org_type`/`risk_level`/`belong_city`/`gang_status`/`active_from`/`disbanded_at` |
| 11 | ENTITY | `ENTITY_MATERIAL` | 案件材料 | 否 | `entity_material` | 实体化主表（缺口补齐） | **本体缺口**：原本体缺少关联案件编号字段；模拟补齐 `case_number`（保留约 5% 空值边界） |
| 12 | ENTITY | `ENTITY_KEY_LOCATION` | 重点位置 | 否 | `entity_key_location` | 实体化主表 | 补充 `location_name`/`location_type`/`belong_city`/`belong_district` 便于地区分析 |
| 13 | ENTITY | `ENTITY_MODEL_CLUE` | 建模线索 | 否 | `entity_model_clue` | 子类型扩展表 | 1:1 关联 `entity_clue`，含 `business_domain`/`feedback_flag`/`model_name` |
| 14 | BEH | `BEH_INPUT_METHOD` | 输入法行为 | 否 | `beh_input_method` | 实体化行为表 | 保留可空 `userid` 边界，内容为模拟检索词 |
| 15 | ABSCIF | `ABSCIF_ENTITY_PERSON` | 自然人_接口 | 是 | `entity_person` | 合并至统一表 | 保留溯源字段；虚构证件号 `99` 开头 |
| 16 | BEH | `BEH_HOTEL_ORDER` | 宾馆订单 | 是 | `beh_hotel_order` | 实体化行为表 | 补充 `hotel_city`/`payment_amount` 供消费与地域分析；保证入住<离店 |
| 17 | BEH | `BEH_SHOPPING_ORDER` | 购物订单 | 是 | `beh_shopping_order` | 实体化行为表 | 补充 `delivery_city`/`is_knife_related`；含 0 元退款边界与高额异常订单 |
| 18 | BEH | `BEH_TRAVEL_ORDER` | 出行订单 | 是 | `beh_travel_order` | 实体化行为表 | 补充 `travel_type_name` 中文枚举；保证出发<到达 |
| 19 | REL | `REL_GROUP_ACCOUNT` | 网络群组成员关系 | 是 | `rel_group_account` | 实体化关系表 | 合并接口层溯源字段；`在群` 记录 `leave_time` 为 NULL |
| 20 | REL | `REL_PERSON_ACCOUNT` | 自然人与网络账号关系 | 否 | `rel_person_account` | 实体化关系表 | 按本体完整保留 `confidence`/`cumulative_count`/`cumulative_days` |
| 21 | ENTITY | `ENTITY_CASE` | 案件 | 否 | `entity_case` | 实体化主表（缺口扩展） | **本体缺口**：原本体缺少独立 `solved_time`/`close_time`/`is_solved`/`case_duration_days`；模拟扩展支持去重破案率与办案时长指标 |
| 22 | ENTITY | `ENTITY_ITEM` | 物品 | 否 | `entity_item` | 实体化主表 | 合并接口层溯源字段 |
| 23 | ABSCIF | `ABSCIF_ENTITY_CRIMINAL_RECORD_PERSON` | 前科人员_接口 | 否 | `entity_criminal_record_person` | 合并至子类型扩展表 | 1:1 关联 `entity_person` |
| 24 | ABSCIF | `ABSCIF` | 抽象和分类 | 否 | 无（逻辑层） | 抽象治理层 | 数据治理分层概念，不建物理表 |
| 25 | ABSCIF | `ABSCIF_ENTITY_CASE_ITEM` | 涉案物品 | 否 | `entity_case_item` | 合并至涉案物品表 | 保留溯源字段 |
| 26 | REL | `REL_CLUE_TASK` | 线索和任务关系 | 否 | `rel_clue_task` | 实体化关系表 | 保证关联时间不早于线索与任务创建时间 |
| 27 | ENTITY | `ENTITY_KEYWORD` | 关键词 | 否 | `entity_keyword` | 实体化主表 | 补充 `risk_level` |
| 28 | REL | `REL_SUSPECTPERSON_CASE` | 嫌疑人和案件关系 | 否 | `rel_suspectperson_case` | 实体化关系表 | 含多嫌疑人同案与跨案串并团伙聚类 |
| 29 | ENTITY | `ENTITY_THEFT_CASE` | 盗抢案件 | 否 | `entity_theft_case` | 子类型扩展表 | **本体缺口**：原本体无盗抢专属属性；模拟补充 `theft_subtype`/`case_location_type`/`loss_amount`/`recovered_amount`/`is_serial_candidate` |
| 30 | ENTITY | `ENTITY_KEY_PERSON` | 重点人员 | 是 | `entity_key_person` | 子类型扩展表 | 可与其他人员子类型重叠 |
| 31 | ENTITY | `ENTITY_INTELLIGENCE` | 情报 | 否 | `entity_intelligence` | 实体化主表 | 保留出刊/发集群/领导批示/转案全部 4 个标志位 |
| 32 | ENTITY | `ENTITY_SUSPECT` | 嫌疑人 | 否 | `entity_suspect` | 子类型扩展表 | 补充模拟风险评分 `risk_score` |
| 33 | ENTITY | `ENTITY_PERMANENT_RESIDENT` | 常驻人员 | 是 | `entity_permanent_resident` | 子类型扩展表 | 与 `entity_person` 重叠关联 |
| 34 | ENTITY | `ENTITY_MENTAL_DISORDER_PERSON` | 精障人员 | 是 | `entity_mental_disorder_person` | 子类型扩展表 | 全部使用脱敏虚构随访描述 |
| 35 | ENTITY | `ENTITY_ACCOMPLICE_MOBILE` | 同伙手机号 | 否 | `entity_accomplice_mobile` | 子类型扩展表 | 通过 `rel_mobile_companion` 与嫌疑手机号关联 |
| 36 | REL | `REL_CLUE_INTELLIGENCE` | 线索和情报关系 | 否 | `rel_clue_intelligence` | 实体化关系表 | 关联 `entity_clue` 与 `entity_intelligence` |
| 37 | BEH | `BEH_MOBILE_LOCATION` | 手机号位置轨迹 | 否 | `beh_mobile_location` | 实体化行为表 | 承接父类 `BEH_LOCATION` 坐标字段 |
| 38 | ENTITY | `ENTITY_PERSON` | 自然人 | 否 | `entity_person` | 实体化主表 | 虚构证件号 `99` 开头、虚构姓名 `姓+演+序号` |
| 39 | ENTITY | `ENTITY_KNIFE_BUYER` | 购刀人员 | 是 | `entity_knife_buyer` | 子类型扩展表 | 与 `beh_shopping_order.is_knife_related=true` 严格联动 |
| 40 | REL | `REL_MOBILE_ACTIVE_LOCATION` | 手机号常活跃地 | 否 | `rel_mobile_active_location` | 实体化关系表 | 补充 `belong_city` 便于按地市统计 |
| 41 | BEHAVIOR | `BEHAVIOR` | 行为本体 | 否 | 无（逻辑层） | 抽象顶层父类 | 不建物理表 |
| 42 | ABSCIF | `ABSCIF_REL_CONTACT_MULTI` | 通讯联系人多维关系_接口 | 是 | `rel_contact_multi` | 补充接口关系表 | 独立补充 3,000 行，不计入 11 类核心关系 10 万基数（已显式说明） |
| 43 | RELATION | `RELATION` | 关系本体 | 否 | 无（逻辑层） | 抽象顶层父类 | 不建物理表 |
| 44 | ENTITY | `ENTITY_CASE_ITEM` | 涉案物品 | 否 | `entity_case_item` | 实体化主表 | 外键关联 `entity_case` 与 `entity_item` |
| 45 | ENTITY | `ENTITY_CRIMINAL_RECORD_PERSON` | 前科人员 | 是 | `entity_criminal_record_person` | 子类型扩展表 | 含 `criminal_type`/`criminal_record` |
| 46 | REL | `REL_MOBILE_ACCOUNT` | 手机号与网络账号关系 | 否 | `rel_mobile_account` | 实体化关系表 | 连接 `entity_mobile` 与 `entity_account` |
| 47 | ENTITY | `ENTITY` | 主体本体 | 否 | 无（逻辑层） | 抽象顶层父类 | 不建物理表 |
| 48 | BEH | `BEH_ACCOUNT_ACTIVITY` | 网络账号活动日志 | 是 | `beh_account_activity` | 实体化行为表 | IP 均采用 RFC5737 测试网段 `198.51.100.x` |
| 49 | ABSCIF | `ABSCIF_ENTITY_ITEM` | 物品 | 否 | `entity_item` | 合并至统一表 | 保留溯源字段 |
| 50 | ENTITY | `ENTITY_ACCOUNT` | 网络账号 | 否 | `entity_account` | 实体化主表 | **安全裁剪**：移除明文 `PASSWORD` 字段 |
| 51 | ENTITY | `ENTITY_GIG_WORKER` | 新业态人员 | 是 | `entity_gig_worker` | 子类型扩展表 | 补充 `platform_role`（骑手/网约车/闪送等模拟分类） |
| 52 | REL | `REL_PERSON_MOBILE` | 自然人与手机号关系 | 否 | `rel_person_mobile` | 实体化关系表 | 含实名/长期使用/疑似借用与置信度 |
| 53 | ENTITY | `ENTITY_TASK` | 任务 | 否 | `entity_task` | 实体化主表 | 保留回复/超期/立案 3 个标志位 |
| 54 | ABSCIF | `ABSCIF_REL_GROUP_ACCOUNT` | 网络群组成员关系_接口 | 是 | `rel_group_account` | 合并至统一表 | 保留溯源字段 |
| 55 | REL | `REL_MOBILE_COMPANION` | 手机号伴随关系 | 否 | `rel_mobile_companion` | 实体化关系表 | 优先关联嫌疑手机号与同伙手机号 |
| 56 | ENTITY | `ENTITY_GROUP` | 网络群组 | 否 | `entity_group` | 实体化主表 | 补充 `create_time` |

---

## 三、能力映射（串并案分析 & 相似案件分析）

原本体包含两项高层分析能力，已在当前平台中通过**预聚合分析宽表视图 + 语义指标 + 标准问答（Golden SQL）**承接（因 `SqlGlotQueryGuardrail` 强制单关系只读安全策略 `single_table_only=True`，跨表关联通过只读 SQL 视图预聚合完成，未弱化安全网关）：

1. **串并案分析**：基于共同嫌疑人或共同团伙识别在侦案件。
   - 视图支撑：`vw_case_situation_wide`（`primary_gang_name`、`is_serial_candidate`、`is_solved=false`）、`vw_person_gang_profile_wide`（`is_serial_suspect`、`involved_case_cnt >= 2`）。
   - 标准问答：`gs_case_top_serial_gangs`、`gs_top_serial_suspects`。
2. **相似案件分析**：基于相同线索、相同嫌疑人或相同团伙关联已办结案件。
   - 视图支撑：`vw_case_situation_wide`、`vw_case_clue_link_wide`、`vw_entity_relation_wide`。
   - 数据设计：前 10 个重点团伙集中分布在深圳/广州/佛山/东莞，每个团伙关联多起在侦与已破案件，可供 QA 编写多跳相似案评测题。

---

## 四、已标注的本体缺口与模拟口径汇总

1. **破案时间与办案时长缺口**：`ENTITY_CASE` 原无 `solved_time`/`close_time`/`is_solved`/`case_duration_days` 字段；本库按模拟业务口径补齐，约束 `case_time <= solved_time <= close_time <= 2026-12-26`，在侦案件对应字段为 `NULL`，当日破案 `case_duration_days = 0`。
2. **组织/团伙属性缺口**：`ENTITY_ORGANIZATION` 原无直接属性；本库补齐 `gang_id`/`gang_name`/`org_type`/`risk_level`/`belong_city`/`belong_district`/`gang_status`/`active_from`/`disbanded_at`。
3. **盗抢案件专属字段缺口**：`ENTITY_THEFT_CASE` 原仅继承案件字段；本库补齐 `theft_subtype`/`case_location_type`/`loss_amount`/`recovered_amount`/`is_serial_candidate`。
4. **案件材料关联案号缺口**：`ENTITY_MATERIAL` 原无 `case_number`；本库补齐并保留约 5% 空值边界。
5. **参考字典与原始取数逻辑缺失**：原参考 JSON 中 `dataRetrievalLogic` 为空，字典仅含编码名称未附全量码值枚举；本库使用规范化中文模拟枚举，并在语义层 `dimensions` 中固化。
6. **密码字段安全裁剪**：`ENTITY_ACCOUNT` / `ABSCIF_ENTITY_ACCOUNT` 原含 `PASSWORD` 字段；本库严禁落库任何密码或哈希值，物理表直接移除该列。
7. **关系口径区分**：11 张核心 `rel_*` 表合计精确 **100,000** 行；`rel_contact_multi`（3,000 行）作为补充接口表单独列示。
8. **跨表问数实现口径**：因平台 `SqlGlotQueryGuardrail` 严格执行 `single_table_only=True`，跨表问数通过 6 张预连接宽表 VIEW 提供，**未关闭或放宽 AST 安全护栏**。
