# 公安案件态势模拟库数据字典（`chatbi_case_situation_biz`）

> **数据库**：本机 Docker `chatbi-postgres`（PostgreSQL 16.15），独立库 `chatbi_case_situation_biz`，schema `public`。
> **只读账号**：`chatbi_case_ro`（`NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS`，仅授予本库 `CONNECT`、schema `USAGE` 与全量表/视图 `SELECT` 权限；禁止写入，且无权连接 `chatbi_sales_biz` 或读取 `chatbi` 元数据表）。
> **固定种子与时间窗**：`SEED = 20261227`，`2025-01-01` 至 `2026-12-26`（`AS_OF_DATE = 2026-12-26`）。

---

## 一、规模总览（精确行数）

| 业务分组 | 目标规模 | 实际落地口径 | 实际行数 |
|---|---:|---|---:|
| 案件（含盗抢） | 10,000 | `entity_case`（其中 `entity_theft_case` 为 3,500 子集） | **10,000**（盗抢 **3,500**） |
| 线索、情报、任务 | 30,000 | `entity_clue`(18,000，含建模线索 4,500) + `entity_intelligence`(5,000) + `entity_task`(7,000) | **30,000** |
| 人员与团伙 | 20,000 | `entity_person`(19,200) + `entity_organization`(800) | **20,000** |
| 电话、账号、群组 | 50,000 | `entity_mobile`(20,000) + `entity_account`(25,000) + `entity_group`(5,000) | **50,000** |
| 出行、住宿、购物 | 100,000 | `beh_travel_order`(35,000) + `beh_hotel_order`(30,000) + `beh_shopping_order`(35,000) | **100,000** |
| 涉案物品与材料 | 20,000 | `entity_item`(6,000) + `entity_case_item`(7,000) + `entity_material`(7,000) | **20,000** |
| 核心关联关系 | 100,000 | 11 张 `rel_*` 核心关系表合计（不含补充表 `rel_contact_multi` 3,000） | **100,000**（补充 **3,000**） |
| 辅助行为与扩展表 | — | 7 张人员子表、2 张手机号子表、4 张辅助日志表、2 张基础表 | 见下表 |
| **物理表总计（44 张）** | — | — | **394,400** |

---

## 二、44 张物理表清单

| 物理表名 | 中文说明 | 精确行数 | 主键 / 核心业务键 | 主要外键 / 关联键 |
|---|---|---:|---|---|
| `entity_case` | 案件主表（含立案破案模拟扩展口径） | 10,000 | `id` / `case_number`(UNIQUE) | — |
| `entity_theft_case` | 盗抢案件子类型扩展表 | 3,500 | `id` / `case_number`(UNIQUE) | FK → `entity_case.case_number` |
| `entity_clue` | 线索主表 | 18,000 | `id` / `clue_id`(UNIQUE) | — |
| `entity_model_clue` | 建模线索子类型扩展表 | 4,500 | `id` / `clue_id`(UNIQUE) | FK → `entity_clue.clue_id` |
| `entity_intelligence` | 情报主表 | 5,000 | `id` / `issue_no`(UNIQUE) | — |
| `entity_task` | 任务主表 | 7,000 | `id` / `task_number`(UNIQUE) | — |
| `entity_person` | 自然人主表（全虚构证件 `99` 开头） | 19,200 | `id` / `cert_number`(UNIQUE) | — |
| `entity_organization` | 组织与团伙主表（补齐缺口属性） | 800 | `id` / `gang_id`(UNIQUE) | — |
| `entity_suspect` | 嫌疑人子类型表 | 6,500 | `id` / `cert_number`(UNIQUE) | FK → `entity_person.cert_number` |
| `entity_key_person` | 重点人员子类型表 | 2,200 | `id` / `cert_number`(UNIQUE) | FK → `entity_person.cert_number` |
| `entity_criminal_record_person` | 前科人员子类型表 | 3,000 | `id` / `cert_number`(UNIQUE) | FK → `entity_person.cert_number` |
| `entity_permanent_resident` | 常驻人员子类型表 | 9,000 | `id` / `cert_number`(UNIQUE) | FK → `entity_person.cert_number` |
| `entity_mental_disorder_person` | 精障人员子类型表 | 600 | `id` / `cert_number`(UNIQUE) | FK → `entity_person.cert_number` |
| `entity_knife_buyer` | 购刀人员子类型表 | 900 | `id` / `cert_number`(UNIQUE) | FK → `entity_person.cert_number` |
| `entity_gig_worker` | 新业态人员子类型表 | 2,400 | `id` / `cert_number`(UNIQUE) | FK → `entity_person.cert_number` |
| `entity_mobile` | 手机号主表（虚构号段 `120`） | 20,000 | `id` / `mobile`(UNIQUE) | — |
| `entity_suspect_mobile` | 嫌疑手机号子类型表 | 4,500 | `id` / `mobile`(UNIQUE) | FK → `entity_mobile.mobile` |
| `entity_accomplice_mobile` | 同伙手机号子类型表 | 2,500 | `id` / `mobile`(UNIQUE) | FK → `entity_mobile.mobile` |
| `entity_account` | 网络账号主表（无密码列） | 25,000 | `id` / `userid`(UNIQUE) | — |
| `entity_group` | 网络群组主表 | 5,000 | `id` / `group_id`(UNIQUE) | — |
| `entity_item` | 物品主表 | 6,000 | `id` / `item_number`(UNIQUE) | — |
| `entity_case_item` | 涉案物品表 | 7,000 | `id` | FK → `entity_case`, `entity_item` |
| `entity_material` | 案件材料表（模拟补充可空案号） | 7,000 | `id` | FK → `entity_case`（约 5% NULL） |
| `entity_key_location` | 重点位置（网格点位） | 500 | `id` | — |
| `entity_keyword` | 涉案/关注关键词词表 | 300 | `id` | — |
| `rel_clue_case` | 线索与案件关系表 | 18,000 | `id` | FK → `entity_clue`, `entity_case` |
| `rel_clue_intelligence` | 线索与情报关系表 | 6,000 | `id` | FK → `entity_clue`, `entity_intelligence` |
| `rel_clue_task` | 线索与任务关系表 | 10,000 | `id` | FK → `entity_clue`, `entity_task` |
| `rel_suspectperson_case` | 嫌疑人与案件关系表 | 15,000 | `id` | FK → `entity_person`, `entity_case` |
| `rel_gang_person` | 团伙成员关系表 | 5,000 | `id` | FK → `entity_organization`, `entity_person` |
| `rel_person_mobile` | 自然人与手机号关系表 | 12,000 | `id` | FK → `entity_person`, `entity_mobile` |
| `rel_person_account` | 自然人与网络账号关系表 | 10,000 | `id` | FK → `entity_person`, `entity_account` |
| `rel_mobile_account` | 手机号与网络账号关系表 | 8,000 | `id` | FK → `entity_mobile`, `entity_account` |
| `rel_group_account` | 网络群组成员关系表 | 8,000 | `id` | FK → `entity_group`, `entity_account` |
| `rel_mobile_companion` | 手机号伴随关系表 | 4,000 | `id` | FK → `entity_mobile` × 2 |
| `rel_mobile_active_location` | 手机号常活跃地表 | 4,000 | `id` | FK → `entity_mobile` |
| `rel_contact_multi` | 通讯联系人多维关系接口表（补充） | 3,000 | `id` | FK → `entity_person`, `entity_mobile`, `entity_account` |
| `beh_travel_order` | 出行订单行为表 | 35,000 | `id` / `order_id`(UNIQUE) | FK → `entity_person` |
| `beh_hotel_order` | 宾馆住宿订单行为表 | 30,000 | `id` / `order_id`(UNIQUE) | FK → `entity_person` |
| `beh_shopping_order` | 购物订单行为表 | 35,000 | `id` / `order_id`(UNIQUE) | FK → `entity_person` |
| `beh_account_activity` | 网络账号活动日志表 | 10,000 | `id` | FK → `entity_account` |
| `beh_mobile_location` | 手机号位置轨迹表 | 6,000 | `id` | FK → `entity_mobile` |
| `beh_input_method` | 输入法行为表 | 3,000 | `id` | FK → `entity_account`（可空） |
| `beh_mobile_input_method` | 手机号输入法行为表 | 2,000 | `id` | FK → `entity_mobile` |

---

## 三、6 张预聚合分析宽表视图（语义层注册对象）

所有视图均已写入 PG 中文表/列注释，并作为单关系数据集注册至语义域 `case_situation`（兼容 `SqlGlotQueryGuardrail` `single_table_only=True` 安全护栏）：

| 视图名 | 中文名称 | 粒度与行数 | 核心字段摘要 |
|---|---|---:|---|
| `vw_case_situation_wide` | 案件态势分析宽表 | 1 行 1 案 / **10,000** 行（无放大） | `case_number`、`case_time`、`case_month`、`solved_time`、`close_time`、`is_solved`、`is_theft_case`、`case_duration_days`、`case_type`、`case_category`、`case_source`、`case_status`、`case_means`、`belong_city`、`belong_district`、`business_domain`、`is_anomaly_flag`、`theft_subtype`、`theft_loss_amount`、`theft_recovered_amount`、`is_serial_candidate`、`clue_cnt`、`intel_cnt`、`task_cnt`、`suspect_cnt`、`gang_cnt`、`primary_gang_name`、`case_item_cnt`、`has_complete_material` |
| `vw_case_clue_link_wide` | 案件线索关联分析宽表 | 关联明细 + 孤立线索 / **24,286** 行 | `link_id`、`clue_id`、`case_number`(孤立线索为空)、`link_date`、`clue_type`、`model_name`、`model_feedback_flag`、`is_solved`、`is_linked_to_case`、`belong_city`、`business_domain` |
| `vw_clue_intel_task_wide` | 线索情报任务处置宽表 | 统一运营记录 / **30,000** 行 | `record_category`(线索/情报/任务)、`record_id`、`sub_type`、`status`、`create_time`、`belong_city`、`is_model_clue`、`feedback_flag`、`transfer_case_flag`、`published_flag`、`leadership_approve_flag`、`reply_flag`、`overdue_flag`、`case_filed_flag`、`linked_case_cnt`、`linked_intel_cnt`、`linked_task_cnt` |
| `vw_person_gang_profile_wide` | 人员团伙画像分析宽表 | 1 人 1 行 / **19,200** 行 | `cert_number`、`realname`、`belong_city`、`is_suspect`、`is_key_person`、`is_criminal_record`、`is_permanent_resident`、`is_mental_disorder`、`is_knife_buyer`、`is_gig_worker`、`gang_cnt`、`primary_gang_name`、`primary_gang_type`、`involved_case_cnt`、`suspect_case_link_cnt`、`is_serial_suspect`、`mobile_cnt`、`account_cnt` |
| `vw_behavior_order_wide` | 出行住宿购物行为宽表 | 统一订单 / **100,000** 行 | `order_category`(出行/宾馆/购物)、`order_id`、`order_time`、`order_status`、`person_cert_number`、`person_name`、`person_city`、`target_city`、`item_summary`、`payment_amount`、`is_suspect_person`、`is_key_person`、`is_knife_related` |
| `vw_entity_relation_wide` | 多维关联关系分析宽表 | 11 类核心关系 / **100,000** 行 | `relation_type`、`rel_id`、`src_type`、`src_id`、`dst_type`、`dst_id`、`detail_tag`、`confidence`、`cumulative_count`、`rel_date` |

---

## 四、脱敏与边界约定

- **虚构证件号**：统一以 `99` 开头（非真实行政区划前缀），18 位字符。
- **虚构手机号**：统一以 `120` 开头（未分配号段），11 位数字。
- **虚构姓名**：统一为 `姓 + 演 + 5位序号`（如 `陈演00001`）。
- **虚构 IP**：统一使用 RFC5737 测试网段 `198.51.100.x`。
- **账号密码**：物理表完全移除密码字段，不存明文或哈希。
- **边界样本**：含 `2025-01-01` / `2026-12-26` 首尾日期、215 起当日破案（0 天）、2,725 起超 180 天积案、6,286 条未挂接孤立线索、2 笔 0 元退款购物订单、约 5% 空 `case_number` 材料记录。
