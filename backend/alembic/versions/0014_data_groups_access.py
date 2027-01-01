"""Redesign access control to V3: pure functional identities + data permission groups.

Revision ID: 0014_data_groups_access
Revises: 0013_simplify_access
Create Date: 2026-12-31 22:30:00
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0014_data_groups_access"
down_revision = "0013_simplify_access"
branch_labels = None
depends_on = None

JSON_TYPE = sa.JSON().with_variant(JSONB(), "postgresql")
BUILTIN_TIERS = frozenset({"viewer", "analyst", "admin"})
TIER_RANK = {"viewer": 0, "analyst": 1, "admin": 2}
BUILTIN_ROLE_DESCS: tuple[tuple[str, str], ...] = (
    ("viewer", "普通成员（问数、看板、已授权数据集浏览、上传文件、本人链路摘要）"),
    ("analyst", "分析师（含普通成员全部能力 + 语义层编辑 + 研发链路追踪）"),
    ("admin", "租户管理员（本租户全部功能与全量已建模数据访问）"),
)

_CASE_CITY_COLS = [
    "belong_city",
    "hotel_city",
    "delivery_city",
    "arrival_city_name",
    "departure_city_name",
]
_CASE_DISTRICT_COLS = ["belong_district"]
_CASE_SENSITIVE_PATTERNS = [
    "*mobile",
    "*phone",
    "phone",
    "*email",
    "address",
    "*_address",
]
_RETAIL_SENSITIVE_PATTERNS = ["*phone", "*mobile", "phone", "*email"]


def _parse_json_obj(raw: object) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    return {}


def _extract_columns(raw_cols: object) -> list[str]:
    if isinstance(raw_cols, str) and raw_cols.strip():
        try:
            raw_cols = json.loads(raw_cols)
        except ValueError:
            return []
    if not isinstance(raw_cols, list):
        return []
    return sorted(
        {
            str(c["name"]).strip()
            for c in raw_cols
            if isinstance(c, dict) and c.get("name") and str(c["name"]).strip()
        }
    )


def _ensure_builtin_role(
    conn: sa.Connection,
    roles_tbl: sa.TableClause,
    *,
    tenant_id: uuid.UUID,
    name: str,
    description: str,
) -> uuid.UUID:
    row = conn.execute(
        sa.select(roles_tbl.c.id).where(
            roles_tbl.c.tenant_id == tenant_id,
            roles_tbl.c.name == name,
        )
    ).first()
    if row is not None:
        conn.execute(
            roles_tbl.update()
            .where(roles_tbl.c.id == row[0])
            .values(description=description, scope="tenant", is_system=True)
        )
        return uuid.UUID(str(row[0]))
    new_id = uuid.uuid4()
    conn.execute(
        roles_tbl.insert().values(
            id=new_id,
            tenant_id=tenant_id,
            name=name,
            description=description,
            scope="tenant",
            is_system=True,
        )
    )
    return new_id


def _normalize_attributes(raw_attrs: object) -> dict[str, dict[str, Any]]:
    if not isinstance(raw_attrs, dict):
        return {}
    label_hints = {
        "belong_city": "所属地市",
        "belong_district": "所属区县",
        "region": "所属大区",
        "channel": "业务渠道",
        "dept": "所属部门",
    }
    out: dict[str, dict[str, Any]] = {}
    for k, v in raw_attrs.items():
        if not isinstance(v, dict):
            continue
        name = str(v.get("name") or k).strip()
        if not name:
            continue
        raw_opts = v.get("options") if isinstance(v.get("options"), list) else []
        opts = [str(o).strip() for o in raw_opts if str(o).strip()]
        label = str(v.get("label") or label_hints.get(name, "")).strip()
        out[name] = {"name": name, "label": label, "options": opts}
    return out


def _normalize_member_values(raw_members: object) -> dict[str, dict[str, list[str]]]:
    if not isinstance(raw_members, dict):
        return {}
    out: dict[str, dict[str, list[str]]] = {}
    for uid, entry in raw_members.items():
        if not isinstance(entry, dict):
            continue
        raw_vals = entry.get("values") if isinstance(entry.get("values"), dict) else {}
        clean_vals: dict[str, list[str]] = {}
        for k, v in raw_vals.items():
            if isinstance(v, list):
                items = [str(x).strip() for x in v if str(x).strip()]
            elif v is not None and str(v).strip():
                items = [str(v).strip()]
            else:
                items = []
            if items:
                clean_vals[str(k)] = list(dict.fromkeys(items))
        out[str(uid)] = clean_vals
    return out


def upgrade() -> None:
    conn = op.get_bind()

    tenants_tbl = sa.table(
        "tenants",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("code", sa.String(64)),
    )
    roles_tbl = sa.table(
        "roles",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("tenant_id", sa.Uuid(as_uuid=True)),
        sa.column("name", sa.String(64)),
        sa.column("description", sa.String(255)),
        sa.column("scope", sa.String(16)),
        sa.column("is_system", sa.Boolean()),
    )
    users_tbl = sa.table(
        "users",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("tenant_id", sa.Uuid(as_uuid=True)),
        sa.column("username", sa.String(64)),
    )
    user_roles_tbl = sa.table(
        "user_roles",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("user_id", sa.Uuid(as_uuid=True)),
        sa.column("role_id", sa.Uuid(as_uuid=True)),
    )
    domains_tbl = sa.table(
        "domains",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("tenant_id", sa.Uuid(as_uuid=True)),
        sa.column("code", sa.String(64)),
        sa.column("is_active", sa.Boolean()),
    )
    datasets_tbl = sa.table(
        "datasets",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("tenant_id", sa.Uuid(as_uuid=True)),
        sa.column("columns_json", JSON_TYPE),
        sa.column("is_active", sa.Boolean()),
    )
    state_tbl = sa.table(
        "access_state",
        sa.column("tenant_id", sa.Uuid(as_uuid=True)),
        sa.column("revision", sa.Integer()),
        sa.column("config", JSON_TYPE),
    )

    tenants = conn.execute(sa.select(tenants_tbl.c.id, tenants_tbl.c.code)).all()
    for raw_tid, tcode in tenants:
        tid = uuid.UUID(str(raw_tid))

        # 1. Ensure built-in identities exist with updated descriptions.
        builtin_ids: dict[str, uuid.UUID] = {}
        for rname, rdesc in BUILTIN_ROLE_DESCS:
            builtin_ids[rname] = _ensure_builtin_role(
                conn, roles_tbl, tenant_id=tid, name=rname, description=rdesc
            )

        # 2. Load existing access_state & tenant custom roles / users.
        st_row = conn.execute(
            sa.select(state_tbl.c.revision, state_tbl.c.config).where(state_tbl.c.tenant_id == tid)
        ).first()
        old_cfg = _parse_json_obj(st_row[1]) if st_row is not None else {}
        if old_cfg.get("version") == 3 and isinstance(old_cfg.get("data_groups"), dict):
            continue

        attrs = _normalize_attributes(old_cfg.get("attributes"))
        member_vals = _normalize_member_values(old_cfg.get("members"))
        old_role_defs = (
            old_cfg.get("role_defs") if isinstance(old_cfg.get("role_defs"), dict) else {}
        )
        old_policies = old_cfg.get("policies") if isinstance(old_cfg.get("policies"), list) else []

        dom_by_code = {
            str(code): str(uuid.UUID(str(did)))
            for did, code in conn.execute(
                sa.select(domains_tbl.c.id, domains_tbl.c.code).where(
                    domains_tbl.c.tenant_id == tid, domains_tbl.c.is_active.is_(True)
                )
            ).all()
        }

        known_columns: dict[str, list[str]] = {}
        for did, raw_cols in conn.execute(
            sa.select(datasets_tbl.c.id, datasets_tbl.c.columns_json).where(
                datasets_tbl.c.tenant_id == tid, datasets_tbl.c.is_active.is_(True)
            )
        ).all():
            cols = _extract_columns(raw_cols)
            if cols:
                known_columns[str(uuid.UUID(str(did)))] = cols

        tenant_users = {
            str(uuid.UUID(str(uid))): str(uname)
            for uid, uname in conn.execute(
                sa.select(users_tbl.c.id, users_tbl.c.username).where(users_tbl.c.tenant_id == tid)
            ).all()
        }

        # Map user -> held roles
        user_role_rows = conn.execute(
            sa.select(
                user_roles_tbl.c.id,
                user_roles_tbl.c.user_id,
                roles_tbl.c.id,
                roles_tbl.c.name,
                roles_tbl.c.scope,
            )
            .join(users_tbl, users_tbl.c.id == user_roles_tbl.c.user_id)
            .join(roles_tbl, roles_tbl.c.id == user_roles_tbl.c.role_id)
            .where(users_tbl.c.tenant_id == tid)
        ).all()

        user_builtin_tiers: dict[str, list[str]] = {uid: [] for uid in tenant_users}
        user_is_super: dict[str, bool] = {uid: False for uid in tenant_users}
        user_custom_roles: dict[str, list[str]] = {uid: [] for uid in tenant_users}
        custom_role_ids_to_drop: set[uuid.UUID] = set()
        custom_role_names: set[str] = set()

        for _link_id, raw_uid, raw_rid, rname, rscope in user_role_rows:
            uid_str = str(uuid.UUID(str(raw_uid)))
            if rscope == "platform" and rname == "super_admin":
                user_is_super[uid_str] = True
            elif rname in BUILTIN_TIERS:
                user_builtin_tiers[uid_str].append(str(rname))
            else:
                user_custom_roles[uid_str].append(str(rname))
                custom_role_names.add(str(rname))
                custom_role_ids_to_drop.add(uuid.UUID(str(raw_rid)))

        # Also collect custom tenant roles with 0 users so they are cleaned from roles table.
        for raw_rid, rname in conn.execute(
            sa.select(roles_tbl.c.id, roles_tbl.c.name).where(
                roles_tbl.c.tenant_id == tid,
                roles_tbl.c.scope == "tenant",
                ~roles_tbl.c.name.in_(BUILTIN_TIERS),
            )
        ).all():
            custom_role_names.add(str(rname))
            custom_role_ids_to_drop.add(uuid.UUID(str(raw_rid)))

        data_groups: dict[str, dict[str, Any]] = {}
        member_groups: dict[str, list[str]] = {uid: [] for uid in tenant_users}

        # 3. Built-in preset migration for police_bureau & retail_corp tenants.
        if tcode == "police_bureau" and "case_situation" in dom_by_code:
            dom_id = dom_by_code["case_situation"]
            attrs.setdefault(
                "belong_city", {"name": "belong_city", "label": "所属地市", "options": []}
            )
            attrs.setdefault(
                "belong_district", {"name": "belong_district", "label": "所属区县", "options": []}
            )
            data_groups["case_prov_group"] = {
                "id": "case_prov_group",
                "name": "省厅全量研判组",
                "description": "公安案件态势域全量数据可见，支持结果导出",
                "can_export": True,
                "domains": [
                    {
                        "domain_id": dom_id,
                        "include_future": True,
                        "include_datasets": [],
                        "exclude_datasets": [],
                    }
                ],
                "extra_datasets": [],
                "row_rule": {
                    "mode": "all_rows",
                    "conditions": [],
                    "when_column_absent": "allow_all",
                },
                "column_rule": {"sensitive_action": "allow", "match_columns": []},
                "overrides": {},
            }
            data_groups["case_city_group"] = {
                "id": "case_city_group",
                "name": "市局本市研判组",
                "description": "按所属地市隔离行数据（公共/无地市表默认放行），敏感通信与地址列部分脱敏",
                "can_export": False,
                "domains": [
                    {
                        "domain_id": dom_id,
                        "include_future": True,
                        "include_datasets": [],
                        "exclude_datasets": [],
                    }
                ],
                "extra_datasets": [],
                "row_rule": {
                    "mode": "by_attributes",
                    "conditions": [
                        {"attribute": "belong_city", "match_columns": _CASE_CITY_COLS},
                    ],
                    "when_column_absent": "allow_all",
                },
                "column_rule": {
                    "sensitive_action": "mask_partial",
                    "match_columns": _CASE_SENSITIVE_PATTERNS,
                },
                "overrides": {},
            }
            data_groups["case_district_group"] = {
                "id": "case_district_group",
                "name": "分局本区民警组",
                "description": "按所属地市与区县双重过滤，敏感通信与地址列完全隐藏",
                "can_export": False,
                "domains": [
                    {
                        "domain_id": dom_id,
                        "include_future": True,
                        "include_datasets": [],
                        "exclude_datasets": [],
                    }
                ],
                "extra_datasets": [],
                "row_rule": {
                    "mode": "by_attributes",
                    "conditions": [
                        {"attribute": "belong_city", "match_columns": _CASE_CITY_COLS},
                        {"attribute": "belong_district", "match_columns": _CASE_DISTRICT_COLS},
                    ],
                    "when_column_absent": "allow_all",
                },
                "column_rule": {
                    "sensitive_action": "deny",
                    "match_columns": _CASE_SENSITIVE_PATTERNS,
                },
                "overrides": {},
            }
            for uid_str, uname in tenant_users.items():
                if (
                    uname in ("case_prov_analyst", "case_dev")
                    or "v2_case_prov" in user_custom_roles[uid_str]
                ):
                    member_groups[uid_str].append("case_prov_group")
                elif (
                    uname in ("case_sz_analyst", "case_no_city")
                    or "v2_case_city" in user_custom_roles[uid_str]
                ):
                    member_groups[uid_str].append("case_city_group")
                elif uname == "case_zh_xiangzhou":
                    member_groups[uid_str].append("case_district_group")
                # Repair case_dev (lost legacy developer role in 0013)
                if uname == "case_dev" and not user_builtin_tiers[uid_str]:
                    user_builtin_tiers[uid_str].append("analyst")

        elif tcode == "retail_corp" and "omni_retail" in dom_by_code:
            dom_id = dom_by_code["omni_retail"]
            attrs.setdefault("region", {"name": "region", "label": "所属大区", "options": []})
            attrs.setdefault("channel", {"name": "channel", "label": "业务渠道", "options": []})
            data_groups["retail_hq_group"] = {
                "id": "retail_hq_group",
                "name": "总部全渠道分析组",
                "description": "全渠道零售域全量数据可见，支持结果导出",
                "can_export": True,
                "domains": [
                    {
                        "domain_id": dom_id,
                        "include_future": True,
                        "include_datasets": [],
                        "exclude_datasets": [],
                    }
                ],
                "extra_datasets": [],
                "row_rule": {
                    "mode": "all_rows",
                    "conditions": [],
                    "when_column_absent": "allow_all",
                },
                "column_rule": {"sensitive_action": "allow", "match_columns": []},
                "overrides": {},
            }
            data_groups["retail_region_group"] = {
                "id": "retail_region_group",
                "name": "大区销售管理组",
                "description": "按所属大区过滤行数据，允许导出，敏感联系方式脱敏",
                "can_export": True,
                "domains": [
                    {
                        "domain_id": dom_id,
                        "include_future": True,
                        "include_datasets": [],
                        "exclude_datasets": [],
                    }
                ],
                "extra_datasets": [],
                "row_rule": {
                    "mode": "by_attributes",
                    "conditions": [{"attribute": "region", "match_columns": ["region"]}],
                    "when_column_absent": "allow_all",
                },
                "column_rule": {
                    "sensitive_action": "mask_partial",
                    "match_columns": _RETAIL_SENSITIVE_PATTERNS,
                },
                "overrides": {},
            }
            data_groups["retail_channel_group"] = {
                "id": "retail_channel_group",
                "name": "大区渠道运营组",
                "description": "按大区与渠道双重过滤，敏感联系方式脱敏",
                "can_export": False,
                "domains": [
                    {
                        "domain_id": dom_id,
                        "include_future": True,
                        "include_datasets": [],
                        "exclude_datasets": [],
                    }
                ],
                "extra_datasets": [],
                "row_rule": {
                    "mode": "by_attributes",
                    "conditions": [
                        {"attribute": "region", "match_columns": ["region"]},
                        {"attribute": "channel", "match_columns": ["channel"]},
                    ],
                    "when_column_absent": "allow_all",
                },
                "column_rule": {
                    "sensitive_action": "mask_partial",
                    "match_columns": _RETAIL_SENSITIVE_PATTERNS,
                },
                "overrides": {},
            }
            data_groups["retail_finance_group"] = {
                "id": "retail_finance_group",
                "name": "财务审计查看组",
                "description": "全渠道只读审计视图，隐藏敏感联系方式",
                "can_export": False,
                "domains": [
                    {
                        "domain_id": dom_id,
                        "include_future": True,
                        "include_datasets": [],
                        "exclude_datasets": [],
                    }
                ],
                "extra_datasets": [],
                "row_rule": {
                    "mode": "all_rows",
                    "conditions": [],
                    "when_column_absent": "allow_all",
                },
                "column_rule": {
                    "sensitive_action": "deny",
                    "match_columns": _RETAIL_SENSITIVE_PATTERNS,
                },
                "overrides": {},
            }
            for uid_str, uname in tenant_users.items():
                if (
                    uname in ("retail_hq", "retail_dev")
                    or "v2_retail_hq" in user_custom_roles[uid_str]
                ):
                    member_groups[uid_str].append("retail_hq_group")
                elif (
                    uname in ("retail_east_mgr", "retail_no_region")
                    or "v2_retail_region" in user_custom_roles[uid_str]
                ):
                    member_groups[uid_str].append("retail_region_group")
                elif (
                    uname == "retail_south_mini"
                    or "v2_retail_channel" in user_custom_roles[uid_str]
                ):
                    member_groups[uid_str].append("retail_channel_group")
                elif uname in ("retail_finance_view", "viewer_finance"):
                    member_groups[uid_str].append("retail_finance_group")
                if uname == "retail_dev" and not user_builtin_tiers[uid_str]:
                    user_builtin_tiers[uid_str].append("analyst")
        else:
            # Generic conversion for any other tenant custom roles & legacy policies.
            for rname in sorted(custom_role_names):
                rdef = (
                    old_role_defs.get(rname) if isinstance(old_role_defs.get(rname), dict) else {}
                )
                can_export = bool(rdef.get("can_export", False))
                extra_ds: list[str] = []
                overrides: dict[str, dict[str, Any]] = {}
                for pol in old_policies:
                    if not isinstance(pol, dict) or pol.get("role") != rname:
                        continue
                    ds_id_str = str(pol.get("dataset") or "").strip()
                    if not ds_id_str:
                        continue
                    if ds_id_str not in extra_ds:
                        extra_ds.append(ds_id_str)
                    p_mode = pol.get("mode", "all_rows")
                    p_filters = pol.get("filters") if isinstance(pol.get("filters"), list) else []
                    p_cols = pol.get("columns") if isinstance(pol.get("columns"), dict) else {}
                    overrides[ds_id_str] = {
                        "row_mode": "by_attributes"
                        if (p_mode == "by_attributes" and p_filters)
                        else "all_rows",
                        "filters": p_filters if p_mode == "by_attributes" else [],
                        "columns": {
                            str(k): str(v)
                            for k, v in p_cols.items()
                            if v in ("allow", "mask_partial", "deny")
                        },
                    }
                data_groups[rname] = {
                    "id": rname,
                    "name": rname,
                    "description": "由旧版自定义角色自动迁移",
                    "can_export": can_export,
                    "domains": [],
                    "extra_datasets": extra_ds,
                    "row_rule": {
                        "mode": "all_rows",
                        "conditions": [],
                        "when_column_absent": "allow_all",
                    },
                    "column_rule": {"sensitive_action": "mask_partial", "match_columns": []},
                    "overrides": overrides,
                }
            for uid_str in tenant_users:
                for cr in user_custom_roles[uid_str]:
                    if cr in data_groups and cr not in member_groups[uid_str]:
                        member_groups[uid_str].append(cr)
                    rdef = old_role_defs.get(cr) if isinstance(old_role_defs.get(cr), dict) else {}
                    t_hint = rdef.get("tier")
                    if t_hint in BUILTIN_TIERS:
                        user_builtin_tiers[uid_str].append(str(t_hint))

        # 4. Normalize every tenant user's user_roles to at most 1 built-in functional identity (+ optional super_admin).
        for uid_str in tenant_users:
            uid_obj = uuid.UUID(uid_str)
            tiers = user_builtin_tiers[uid_str]
            best_tier: str | None = max(tiers, key=lambda t: TIER_RANK[t]) if tiers else None
            if best_tier is None and not user_is_super[uid_str]:
                best_tier = "viewer"
            # Remove all tenant-scoped role links for this user, then insert canonical single identity.
            tenant_link_ids = list(
                conn.execute(
                    sa.select(user_roles_tbl.c.id)
                    .join(roles_tbl, roles_tbl.c.id == user_roles_tbl.c.role_id)
                    .where(
                        user_roles_tbl.c.user_id == uid_obj,
                        roles_tbl.c.scope == "tenant",
                    )
                ).scalars()
            )
            if tenant_link_ids:
                conn.execute(
                    user_roles_tbl.delete().where(user_roles_tbl.c.id.in_(tenant_link_ids))
                )
            if best_tier is not None:
                conn.execute(
                    user_roles_tbl.insert().values(
                        id=uuid.uuid4(),
                        user_id=uid_obj,
                        role_id=builtin_ids[best_tier],
                    )
                )

        # 5. Remove obsolete custom roles from roles table (only built-ins + platform super_admin remain).
        if custom_role_ids_to_drop:
            conn.execute(
                user_roles_tbl.delete().where(user_roles_tbl.c.role_id.in_(custom_role_ids_to_drop))
            )
            conn.execute(roles_tbl.delete().where(roles_tbl.c.id.in_(custom_role_ids_to_drop)))

        # 6. Persist V3 AccessState config.
        members_out: dict[str, dict[str, Any]] = {}
        all_member_uids = sorted(set(member_vals.keys()) | set(member_groups.keys()))
        for uid_str in all_member_uids:
            grps = list(dict.fromkeys(member_groups.get(uid_str, [])))
            vals = member_vals.get(uid_str, {})
            if grps or vals:
                members_out[uid_str] = {"groups": grps, "values": vals}

        new_cfg = {
            "version": 3,
            "attributes": attrs,
            "data_groups": data_groups,
            "members": members_out,
            "known_columns": known_columns,
            "rebound_datasets": [],
        }
        if st_row is None:
            is_empty_new = not (attrs or data_groups or members_out or known_columns)
            conn.execute(
                state_tbl.insert().values(
                    tenant_id=tid,
                    revision=0 if is_empty_new else 1,
                    config=new_cfg,
                )
            )
        else:
            prev_rev = int(st_row[0])
            is_empty_clean = prev_rev == 0 and not (
                attrs or data_groups or members_out or known_columns
            )
            conn.execute(
                state_tbl.update()
                .where(state_tbl.c.tenant_id == tid)
                .values(revision=0 if is_empty_clean else prev_rev + 1, config=new_cfg)
            )


def downgrade() -> None:
    conn = op.get_bind()
    state_tbl = sa.table(
        "access_state",
        sa.column("tenant_id", sa.Uuid(as_uuid=True)),
        sa.column("revision", sa.Integer()),
        sa.column("config", JSON_TYPE),
    )
    rows = conn.execute(
        sa.select(state_tbl.c.tenant_id, state_tbl.c.revision, state_tbl.c.config)
    ).all()
    for tid, rev, raw_cfg in rows:
        cfg = _parse_json_obj(raw_cfg)
        raw_attrs = cfg.get("attributes") if isinstance(cfg.get("attributes"), dict) else {}
        clean_attrs: dict[str, dict[str, Any]] = {}
        for k, v in raw_attrs.items():
            if isinstance(v, dict):
                clean_attrs[str(k)] = {
                    "name": str(v.get("name") or k),
                    "options": list(v.get("options") or []),
                }
        raw_members = cfg.get("members") if isinstance(cfg.get("members"), dict) else {}
        clean_members: dict[str, dict[str, Any]] = {}
        for uid, entry in raw_members.items():
            if isinstance(entry, dict):
                vals = entry.get("values") if isinstance(entry.get("values"), dict) else {}
                clean_members[str(uid)] = {"values": vals}
        known_cols = cfg.get("known_columns") if isinstance(cfg.get("known_columns"), dict) else {}
        v2_cfg = {
            "attributes": clean_attrs,
            "members": clean_members,
            "role_defs": {},
            "policies": [],
            "dataset_classified": known_cols,
        }
        conn.execute(
            state_tbl.update()
            .where(state_tbl.c.tenant_id == tid)
            .values(revision=int(rev) + 1, config=v2_cfg)
        )
