"""Fixed constants, dictionaries, and scale targets for the synthetic case situation dataset.

Safety & provenance rules:
- 100% synthetic data generated from a fixed seed and fixed date window.
- Zero real personal information, zero real case numbers, zero source internal IDs.
- Phone numbers use unallocated prefix `120` (11 digits) and citizen IDs use reserved
  fake administrative prefix `99` (18 chars) so values can never collide with real identities.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

# Fixed reproducibility parameters
SEED = 20261227
START_DATE = date(2025, 1, 1)
AS_OF_DATE = date(2026, 12, 26)
AS_OF_DT = datetime(2026, 12, 26, 23, 59, 59, tzinfo=UTC)
START_DT = datetime(2025, 1, 1, 0, 0, 0, tzinfo=UTC)

# Dedicated DB & read-only role defaults (never point at chatbi / chatbi_sales_biz / postgres)
DEFAULT_BIZ_DB = "chatbi_case_situation_biz"
DEFAULT_RO_ROLE = "chatbi_case_ro"
DATASOURCE_NAME = "公安案件态势库（PG16 只读）"
DOMAIN_CODE = "case_situation"
DOMAIN_NAME = "公安案件态势域"

FORBIDDEN_TARGET_DBS = frozenset(
    {"chatbi", "chatbi_sales_biz", "postgres", "template0", "template1"}
)

# Exact scale targets
TARGET_COUNTS: dict[str, int] = {
    # A. 案件含盗抢 1万
    "entity_case": 10_000,
    "entity_theft_case": 3_500,
    # B. 线索情报任务 3万 (18k + 5k + 7k = 30k)
    "entity_clue": 18_000,
    "entity_model_clue": 4_500,
    "entity_intelligence": 5_000,
    "entity_task": 7_000,
    # C. 人员团伙 2万 (19.2k + 0.8k = 20k)
    "entity_person": 19_200,
    "entity_organization": 800,
    "entity_suspect": 6_500,
    "entity_key_person": 2_200,
    "entity_criminal_record_person": 3_000,
    "entity_permanent_resident": 9_000,
    "entity_mental_disorder_person": 600,
    "entity_knife_buyer": 900,
    "entity_gig_worker": 2_400,
    # D. 电话账号群组 5万 (20k + 25k + 5k = 50k)
    "entity_mobile": 20_000,
    "entity_suspect_mobile": 4_500,
    "entity_accomplice_mobile": 2_500,
    "entity_account": 25_000,
    "entity_group": 5_000,
    # E. 出行住宿购物 10万 (35k + 30k + 35k = 100k)
    "beh_travel_order": 35_000,
    "beh_hotel_order": 30_000,
    "beh_shopping_order": 35_000,
    # Supporting behavior / auxiliary tables
    "beh_account_activity": 10_000,
    "beh_mobile_location": 6_000,
    "beh_input_method": 3_000,
    "beh_mobile_input_method": 2_000,
    "entity_key_location": 500,
    "entity_keyword": 300,
    # F. 涉案物品材料 2万 (6k + 7k + 7k = 20k)
    "entity_item": 6_000,
    "entity_case_item": 7_000,
    "entity_material": 7_000,
    # G. 核心关系 10万 (sum of 11 core REL_* tables = 100,000 exact)
    "rel_clue_case": 18_000,
    "rel_clue_intelligence": 6_000,
    "rel_clue_task": 10_000,
    "rel_suspectperson_case": 15_000,
    "rel_gang_person": 5_000,
    "rel_person_mobile": 12_000,
    "rel_person_account": 10_000,
    "rel_mobile_account": 8_000,
    "rel_group_account": 8_000,
    "rel_mobile_companion": 4_000,
    "rel_mobile_active_location": 4_000,
    # Supplementary interface relation table
    "rel_contact_multi": 3_000,
}

# Guangdong administrative divisions (synthetic distribution weights)
CITY_DISTRICTS: dict[str, tuple[list[str], float, tuple[float, float]]] = {
    "广州市": (["天河区", "越秀区", "海珠区", "白云区", "番禺区", "黄埔区"], 0.22, (113.26, 23.13)),
    "深圳市": (["福田区", "南山区", "宝安区", "龙岗区", "罗湖区", "龙华区"], 0.23, (114.06, 22.54)),
    "佛山市": (["禅城区", "南海区", "顺德区", "三水区"], 0.11, (113.12, 23.02)),
    "东莞市": (["南城街道", "东城街道", "长安镇", "虎门镇"], 0.11, (113.75, 23.02)),
    "珠海市": (["香洲区", "斗门区", "金湾区"], 0.06, (113.57, 22.27)),
    "惠州市": (["惠城区", "惠阳区", "博罗县"], 0.07, (114.41, 23.11)),
    "中山市": (["石岐街道", "东区街道", "小榄镇"], 0.06, (113.39, 22.52)),
    "汕头市": (["金平区", "龙湖区", "潮阳区"], 0.05, (116.68, 23.35)),
    "江门市": (["蓬江区", "江海区", "新会区"], 0.05, (113.08, 22.58)),
    "湛江市": (["赤坎区", "霞山区", "麻章区"], 0.04, (110.36, 21.27)),
}

CITIES: list[str] = list(CITY_DISTRICTS.keys())
CITY_WEIGHTS: list[float] = [CITY_DISTRICTS[c][1] for c in CITIES]

CITY_AREA_CODES: dict[str, int] = {
    "广州市": 440100,
    "深圳市": 440300,
    "珠海市": 440400,
    "汕头市": 440500,
    "佛山市": 440600,
    "江门市": 440700,
    "湛江市": 440800,
    "惠州市": 441300,
    "东莞市": 441900,
    "中山市": 442000,
}

# Business dictionaries (simulated standard labels matching ontology dictionary concepts)
CASE_TYPES = ["刑事案件", "行政案件"]
CASE_CATEGORIES_NON_THEFT = [
    "电信网络诈骗",
    "网络赌博",
    "侵犯公民个人信息",
    "寻衅滋事",
    "帮助信息网络犯罪",
]
CASE_CATEGORIES_THEFT = ["入室盗窃", "扒窃", "盗窃电动车", "盗窃车内财物", "抢夺", "抢劫"]
CASE_CLASSIFIES = ["侵财类", "涉网类", "治安类", "重点专案"]
CASE_SOURCES = ["群众报案", "线索核查转案", "情报研判转案", "巡查发现", "上级交办", "跨区域移交"]
CASE_SOURCE_SYSTEMS = [
    "警综平台(模拟)",
    "网安执法系统(模拟)",
    "情报研判平台(模拟)",
    "接处警系统(模拟)",
]
CASE_STATUSES_SOLVED = ["已破案", "已结案", "移送起诉"]
CASE_STATUSES_UNSOLVED = ["在侦", "立案侦查", "挂起待核"]
SCOUT_STATUSES_SOLVED = ["侦查终结", "已归档"]
SCOUT_STATUSES_UNSOLVED = ["初查中", "深度研判", "布控抓捕", "协同核查"]
BUSINESS_DOMAINS = ["网安侦查", "刑侦侵财", "情报研判", "治安防控", "大数据建模"]
CASE_MEANS_THEFT = [
    "技术开锁入室",
    "拉车门盗窃",
    "剪锁盗窃电动车",
    "飞车抢夺",
    "团伙踩点扒窃",
    "夜间翻窗盗窃",
    "撬门入室盗窃",
    "持械威胁抢劫",
]
CASE_MEANS_OTHER = [
    "虚假投资理财诱导",
    "冒充客服退款诈骗",
    "刷单返利诈骗",
    "虚拟币洗钱转移",
    "网络赌球抽水",
    "撞库拖库窃取数据",
    "出租两卡协助转账",
    "社交群引流推广",
    "木马钓鱼窃密",
    "线下聚众冲突",
]

THEFT_LOCATION_TYPES = ["住宅小区", "沿街商铺", "地下车库", "地铁公交", "夜市商圈", "城中村巷道"]
CLUE_VALUE_TYPES = ["手机号", "网络账号", "银行卡号", "IP地址", "设备IMEI", "群组号"]
CLUE_STATUSES = ["待核查", "核查中", "已成案", "已反馈", "已归档", "无效闭环"]
CLUE_LEVELS = ["一级", "二级", "三级"]
CLUE_TYPES = ["基础线索", "涉网线索", "串并线索", "建模线索"]
MODEL_NAMES = [
    "异常资金快进快出模型",
    "夜间高频伴随预警模型",
    "盗抢高危团伙聚类模型",
    "两卡异常开户识别模型",
    "群组涉诈引流监测模型",
    "重点人员异地聚集模型",
    "涉刀高危购买关联模型",
    "跨城连续作案时空模型",
]

INTEL_TYPES = ["专题情报", "预警情报", "动态情报", "线索研判报告", "串并专报"]
TASK_TYPES = [
    "案事件初查",
    "情报专案侦察",
    "刑事案件协查",
    "行政案件核查",
    "重点人网上管控",
    "大数据建模核查",
    "信息监控预警",
]
TASK_STATUSES = ["待签收", "办理中", "待审核", "已办结", "已超期办结", "已退回"]

DISPOSAL_MEASURES = [
    "刑事拘留",
    "取保候审",
    "行政拘留",
    "监视居住",
    "上网追逃",
    "教育训诫",
    "待处置",
]
SUSPECT_SOURCES = ["现场抓获", "技术追踪", "线索落地", "串并挖掘", "群众举报", "主动投案"]

ORG_TYPES = ["盗抢团伙", "电诈洗钱团伙", "涉赌推广团伙", "两卡黑产团伙", "窃密盗号团伙"]
RISK_LEVELS = ["高危", "中危", "低危"]
GANG_STATUSES = ["活跃", "打掉收网", "潜伏监测"]

ISP_TYPES = [1, 2, 3]  # 1:模拟移动 2:模拟联通 3:模拟电信
ISP_NAMES = {1: "模拟移动", 2: "模拟联通", 3: "模拟电信"}
APP_TYPES = [1001, 1002, 1003, 1004, 1005, 1006]
APP_NAMES = {
    1001: "即时通信A",
    1002: "社交平台B",
    1003: "短视频C",
    1004: "电商平台D",
    1005: "出行平台E",
    1006: "住宿平台F",
}
ACCOUNT_CATEGORIES = ["个人社交", "电商买家", "资金收付", "推广引流", "群控小号"]
ACCOUNT_STATUSES = ["正常", "异常冻结", "已注销", "重点关注"]
GROUP_TYPES = [1, 2, 3, 4]  # 1:综合交流 2:交易撮合 3:同城聚集 4:隐蔽联络
GROUP_ROLES = ["群主", "管理员", "普通成员"]
GROUP_MEMBER_STATUSES = ["在群", "已退群", "被移出"]

TRAVEL_TYPES = [1, 2, 3]  # 1:高铁 2:民航 3:长途大巴
TRAVEL_TYPE_NAMES = {1: "高铁", 2: "民航", 3: "长途大巴"}
ORDER_STATUSES = ["已完成", "已取消", "已退款", "待出行"]
SHOPPING_PRODUCTS = [
    ("便携开锁工具套装", 128.0),
    ("二手智能手机", 899.0),
    ("无线路由器", 199.0),
    ("对讲机双机装", 350.0),
    ("户外折叠刀具", 168.0),
    ("大容量充电宝", 149.0),
    ("电动工具配件", 280.0),
    ("流量卡读卡器", 89.0),
    ("普通日用品", 59.0),
    ("运动鞋服", 320.0),
    ("行车记录仪", 420.0),
    ("笔记本电脑", 4599.0),
]

ITEM_TYPES = ["作案工具", "被盗赃物", "电子物证", "资金载体", "通讯设备", "身份伪造物"]
ITEM_NAMES_BY_TYPE: dict[str, list[str]] = {
    "作案工具": ["液压剪", "开锁拨片", "撬棍", "手套口罩组合", "信号屏蔽器"],
    "被盗赃物": ["电动自行车", "智能手机", "黄金首饰", "笔记本电脑", "高档手表", "现金包裹"],
    "电子物证": ["U盘", "固态硬盘", "监控录像切片", "路由器固件"],
    "资金载体": ["涉案银行卡", "POS终端", "对公U盾", "虚拟币冷钱包"],
    "通讯设备": ["备用手机", "猫池设备", "物联网卡槽", "无线网卡"],
    "身份伪造物": ["伪造证件", "他人身份证件", "伪造车牌"],
}

DATA_SOURCES = [
    "SRC_JZ_SIM",
    "SRC_WA_SIM",
    "SRC_TX_SIM",
    "SRC_CX_SIM",
    "SRC_ZS_SIM",
    "SRC_DS_SIM",
]
PERSON_KEY_TYPES = ["涉稳重点", "侵财高危", "涉诈前科", "在逃关注", "重点防控"]
CRIMINAL_TYPES = ["盗窃", "抢夺", "诈骗", "赌博", "寻衅滋事", "掩饰隐瞒犯罪所得"]
SURNAMES = [
    "陈",
    "林",
    "黄",
    "张",
    "李",
    "王",
    "吴",
    "刘",
    "周",
    "赵",
    "郑",
    "谢",
    "杨",
    "许",
    "何",
]
OFFICER_NAMES = [f"民警演练{i:02d}" for i in range(1, 25)]

# Anomaly months for realistic trend/spike detection
ANOMALY_MONTHS = {(2026, 7), (2026, 10)}
ANOMALY_CITIES = {"深圳市", "广州市", "佛山市"}

# 56-ontology mapping registry (NO source domainId/ontologyId/treModuleId/abilityId)
ONTOLOGY_MAPPING_INDEX: list[tuple[int, str, str, str, bool, str, str]] = [
    (1, "REL", "REL_CLUE_CASE", "线索和案件关系", False, "rel_clue_case", "实体化关系表"),
    (2, "REL", "REL_GANG_PERSON", "团伙成员关系", False, "rel_gang_person", "实体化关系表"),
    (3, "ENTITY", "ENTITY_MOBILE", "手机号", False, "entity_mobile", "实体化主表"),
    (
        4,
        "BEH",
        "BEH_MOBILE_INPUT_METHOD",
        "手机号输入法行为",
        False,
        "beh_mobile_input_method",
        "实体化行为表",
    ),
    (
        5,
        "ENTITY",
        "ENTITY_SUSPECT_MOBILE",
        "嫌疑手机号",
        False,
        "entity_suspect_mobile",
        "子类型扩展表",
    ),
    (
        6,
        "ABSCIF",
        "ABSCIF_ENTITY_ACCOUNT",
        "网络账号_接口",
        True,
        "entity_account",
        "合并至统一表(保留溯源字段)",
    ),
    (7, "ENTITY", "ENTITY_CLUE", "线索", False, "entity_clue", "实体化主表"),
    (
        8,
        "ABSCIF",
        "ABSCIF_ENTITY_MOBILE",
        "手机号_接口",
        True,
        "entity_mobile",
        "合并至统一表(保留溯源字段)",
    ),
    (
        9,
        "BEH",
        "BEH_LOCATION",
        "位置轨迹",
        False,
        "beh_mobile_location",
        "抽象父类(由子表承接)",
    ),
    (
        10,
        "ENTITY",
        "ENTITY_ORGANIZATION",
        "组织",
        False,
        "entity_organization",
        "实体化主表(缺口补齐)",
    ),
    (
        11,
        "ENTITY",
        "ENTITY_MATERIAL",
        "案件材料",
        False,
        "entity_material",
        "实体化主表(补关联案号)",
    ),
    (
        12,
        "ENTITY",
        "ENTITY_KEY_LOCATION",
        "重点位置",
        False,
        "entity_key_location",
        "实体化主表",
    ),
    (
        13,
        "ENTITY",
        "ENTITY_MODEL_CLUE",
        "建模线索",
        False,
        "entity_model_clue",
        "子类型扩展表",
    ),
    (
        14,
        "BEH",
        "BEH_INPUT_METHOD",
        "输入法行为",
        False,
        "beh_input_method",
        "实体化行为表",
    ),
    (
        15,
        "ABSCIF",
        "ABSCIF_ENTITY_PERSON",
        "自然人_接口",
        True,
        "entity_person",
        "合并至统一表(保留溯源字段)",
    ),
    (16, "BEH", "BEH_HOTEL_ORDER", "宾馆订单", True, "beh_hotel_order", "实体化行为表"),
    (17, "BEH", "BEH_SHOPPING_ORDER", "购物订单", True, "beh_shopping_order", "实体化行为表"),
    (18, "BEH", "BEH_TRAVEL_ORDER", "出行订单", True, "beh_travel_order", "实体化行为表"),
    (19, "REL", "REL_GROUP_ACCOUNT", "网络群组成员关系", True, "rel_group_account", "实体化关系表"),
    (
        20,
        "REL",
        "REL_PERSON_ACCOUNT",
        "自然人与网络账号关系",
        False,
        "rel_person_account",
        "实体化关系表",
    ),
    (
        21,
        "ENTITY",
        "ENTITY_CASE",
        "案件",
        False,
        "entity_case",
        "实体化主表(含破案扩展口径)",
    ),
    (22, "ENTITY", "ENTITY_ITEM", "物品", False, "entity_item", "实体化主表"),
    (
        23,
        "ABSCIF",
        "ABSCIF_ENTITY_CRIMINAL_RECORD_PERSON",
        "前科人员_接口",
        False,
        "entity_criminal_record_person",
        "合并至子类型扩展表",
    ),
    (24, "ABSCIF", "ABSCIF", "抽象和分类", False, "N/A", "抽象治理层(不建物理表)"),
    (
        25,
        "ABSCIF",
        "ABSCIF_ENTITY_CASE_ITEM",
        "涉案物品",
        False,
        "entity_case_item",
        "合并至涉案物品表",
    ),
    (26, "REL", "REL_CLUE_TASK", "线索和任务关系", False, "rel_clue_task", "实体化关系表"),
    (27, "ENTITY", "ENTITY_KEYWORD", "关键词", False, "entity_keyword", "实体化主表"),
    (
        28,
        "REL",
        "REL_SUSPECTPERSON_CASE",
        "嫌疑人和案件关系",
        False,
        "rel_suspectperson_case",
        "实体化关系表",
    ),
    (29, "ENTITY", "ENTITY_THEFT_CASE", "盗抢案件", False, "entity_theft_case", "子类型扩展表"),
    (30, "ENTITY", "ENTITY_KEY_PERSON", "重点人员", True, "entity_key_person", "子类型扩展表"),
    (31, "ENTITY", "ENTITY_INTELLIGENCE", "情报", False, "entity_intelligence", "实体化主表"),
    (32, "ENTITY", "ENTITY_SUSPECT", "嫌疑人", False, "entity_suspect", "子类型扩展表"),
    (
        33,
        "ENTITY",
        "ENTITY_PERMANENT_RESIDENT",
        "常驻人员",
        True,
        "entity_permanent_resident",
        "子类型扩展表",
    ),
    (
        34,
        "ENTITY",
        "ENTITY_MENTAL_DISORDER_PERSON",
        "精障人员",
        True,
        "entity_mental_disorder_person",
        "子类型扩展表",
    ),
    (
        35,
        "ENTITY",
        "ENTITY_ACCOMPLICE_MOBILE",
        "同伙手机号",
        False,
        "entity_accomplice_mobile",
        "子类型扩展表",
    ),
    (
        36,
        "REL",
        "REL_CLUE_INTELLIGENCE",
        "线索和情报关系",
        False,
        "rel_clue_intelligence",
        "实体化关系表",
    ),
    (
        37,
        "BEH",
        "BEH_MOBILE_LOCATION",
        "手机号位置轨迹",
        False,
        "beh_mobile_location",
        "实体化行为表",
    ),
    (38, "ENTITY", "ENTITY_PERSON", "自然人", False, "entity_person", "实体化主表"),
    (39, "ENTITY", "ENTITY_KNIFE_BUYER", "购刀人员", True, "entity_knife_buyer", "子类型扩展表"),
    (
        40,
        "REL",
        "REL_MOBILE_ACTIVE_LOCATION",
        "手机号常活跃地",
        False,
        "rel_mobile_active_location",
        "实体化关系表",
    ),
    (41, "BEHAVIOR", "BEHAVIOR", "行为本体", False, "N/A", "抽象顶层父类(不建物理表)"),
    (
        42,
        "ABSCIF",
        "ABSCIF_REL_CONTACT_MULTI",
        "通讯联系人多维关系_接口",
        True,
        "rel_contact_multi",
        "补充接口关系表",
    ),
    (43, "RELATION", "RELATION", "关系本体", False, "N/A", "抽象顶层父类(不建物理表)"),
    (44, "ENTITY", "ENTITY_CASE_ITEM", "涉案物品", False, "entity_case_item", "实体化主表"),
    (
        45,
        "ENTITY",
        "ENTITY_CRIMINAL_RECORD_PERSON",
        "前科人员",
        True,
        "entity_criminal_record_person",
        "子类型扩展表",
    ),
    (
        46,
        "REL",
        "REL_MOBILE_ACCOUNT",
        "手机号与网络账号关系",
        False,
        "rel_mobile_account",
        "实体化关系表",
    ),
    (47, "ENTITY", "ENTITY", "主体本体", False, "N/A", "抽象顶层父类(不建物理表)"),
    (
        48,
        "BEH",
        "BEH_ACCOUNT_ACTIVITY",
        "网络账号活动日志",
        True,
        "beh_account_activity",
        "实体化行为表",
    ),
    (
        49,
        "ABSCIF",
        "ABSCIF_ENTITY_ITEM",
        "物品",
        False,
        "entity_item",
        "合并至统一表(保留溯源字段)",
    ),
    (
        50,
        "ENTITY",
        "ENTITY_ACCOUNT",
        "网络账号",
        False,
        "entity_account",
        "实体化主表(移除明文密码)",
    ),
    (51, "ENTITY", "ENTITY_GIG_WORKER", "新业态人员", True, "entity_gig_worker", "子类型扩展表"),
    (
        52,
        "REL",
        "REL_PERSON_MOBILE",
        "自然人与手机号关系",
        False,
        "rel_person_mobile",
        "实体化关系表",
    ),
    (53, "ENTITY", "ENTITY_TASK", "任务", False, "entity_task", "实体化主表"),
    (
        54,
        "ABSCIF",
        "ABSCIF_REL_GROUP_ACCOUNT",
        "网络群组成员关系_接口",
        True,
        "rel_group_account",
        "合并至统一表(保留溯源字段)",
    ),
    (
        55,
        "REL",
        "REL_MOBILE_COMPANION",
        "手机号伴随关系",
        False,
        "rel_mobile_companion",
        "实体化关系表",
    ),
    (56, "ENTITY", "ENTITY_GROUP", "网络群组", False, "entity_group", "实体化主表"),
]
