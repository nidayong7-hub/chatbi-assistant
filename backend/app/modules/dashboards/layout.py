"""Rebuild the visible semantic catalog before serving even cached data."""

from __future__ import annotations

import re
from functools import cached_property, lru_cache
from itertools import zip_longest
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value
from sqlglot import exp
from sqlglot.errors import SqlglotError

from app.core.errors import ConflictError, ForbiddenError, NotFoundError, ValidationDomainError
from app.db.models import (
    Dashboard,
    DashboardCard,
    Dataset,
    Dimension,
    DimensionValueEntry,
    Domain,
    Metric,
    UploadedFile,
)
from app.modules.audit.projection import can_view_dev_trace
from app.modules.nl2sql.policy_loader import ResolvedDatasetBundle as Bundle
from app.modules.nl2sql.policy_loader import resolve_dataset_bundle
from app.modules.query_guard import QueryGuardError, UserSecurityContext
from app.modules.query_guard.bindings import config_column_key, name_key
from app.modules.semantic.authz import assert_domain_read, has_explicit_manage

from .cache import digest
from .schemas import Card, Chart, Options, Relative, Revision, Save

Json = dict[str, Any]


def invalid() -> ValidationDomainError:
    return ValidationDomainError("请检查卡片口径、维度及图型", code="INVALID_CARD")


def pending(m: Metric | None) -> bool:
    return bool(m and m.compute_mode == "python" and m.status != "certified")


def supports_group(m: Metric | None) -> bool:
    return (
        not m
        or m.compute_mode == "sql"
        or (not pending(m) and (m.python_config or {}).get("scope", "group") == "group")
    )


# Cache only dialect-specific identifier parsing, never authorization decisions.
_column_key = lru_cache(maxsize=4096)(config_column_key)


def safe_column(b: Bundle, col: str | exp.Identifier | None) -> bool:
    # Semantic fields are bare names. Compiled SQL must retain the AST quote flag.
    if col is None:
        return False
    ident = exp.to_identifier(col, quoted=False) if isinstance(col, str) else col
    if not re.fullmatch(r"[A-Za-z_]\w*", ident.name):
        return False
    cfg = b.build_guard_config()
    try:
        key = name_key(ident, b.dialect)
        # Dashboards exclude masks as well as denies, conservatively across case variants.
        if any(
            rule.action != "allow"
            and _column_key(rule.column_name, b.dialect).lower() == key.lower()
            for rule in cfg.cls_rules
        ):
            return False
        return any(
            re.fullmatch(r'(["`]?)[A-Za-z_]\w*\1', entry) and _column_key(entry, b.dialect) == key
            for entry in cfg.allowed_columns
        )
    except (QueryGuardError, SqlglotError):
        return False


def fields(obj: Any) -> Json:
    return {
        c.name: getattr(obj, c.name)
        for c in obj.__table__.columns
        if c.name not in {"embedding", "history_json", "credentials_encrypted"}
    }


def fingerprint(ctx: UserSecurityContext, session: str, bundles: list[Bundle]) -> str:
    return digest(
        ctx.effective_tenant_id,
        session,
        ctx.model_dump(mode="json"),
        [
            [
                b.build_guard_config().model_dump(mode="json"),
                *[
                    fields(o)
                    for o in [
                        b.domain,
                        b.dataset,
                        b.datasource,
                        *b.metrics,
                        *b.dimensions,
                        *b.business_rules,
                    ]
                ],
            ]
            for b in bundles
        ],
        tenant_id=ctx.effective_tenant_id,
    )


async def can_edit(db: AsyncSession, ctx: UserSecurityContext, domain_id: UUID) -> bool:
    return ctx.has_role("admin") or (
        bool(set(ctx.roles) - {"viewer"}) and await has_explicit_manage(db, ctx, domain_id)
    )


def automatic(bundles: list[Bundle], enums: list[Dimension]) -> tuple[str, list[Card]]:
    tier = (
        "certified" if any(m.status == "certified" for b in bundles for m in b.metrics) else "draft"
    )
    candidates = [[m for m in b.metrics if m.status == tier] for b in bundles]
    metrics = [m for group in zip_longest(*candidates) for m in group if m]
    cards: list[Card] = []

    def add(ds: UUID, m: Metric | None, chart: Chart, dim: Dimension | None = None) -> None:
        if len(cards) >= 8:
            return
        cards.append(
            Card(
                dataset_id=ds,
                kind="metric" if m else "record_count",
                metric_id=m.id if m else None,
                chart_type=chart,
                position=len(cards),
                width="full" if chart in ("line", "table") else "half",
                options=Options(dimension_ids=[dim.id] if dim else []),
            )
        )

    for m in metrics[:4]:
        add(m.dataset_id, m, "kpi")
    if not metrics or all(pending(m) for m in metrics):
        for b in bundles:
            add(b.dataset.id, None, "kpi")
            if safe_column(b, b.dataset.default_time_column):
                add(b.dataset.id, None, "line")
        return ("draft" if metrics else "inventory"), cards
    timed = {b.dataset.id for b in bundles if safe_column(b, b.dataset.default_time_column)}
    grouped = [m for m in metrics if supports_group(m)]
    trend = next((m for m in grouped if m.dataset_id in timed), None)
    if trend:
        add(trend.dataset_id, trend, "line")
    pairs = [(m, d) for m in grouped for d in enums if m.dataset_id == d.dataset_id]
    if pairs:
        m, d = pairs[0]
        add(m.dataset_id, m, "bar", d)
        other, dim = pairs[1] if len(pairs) > 1 else pairs[0]
        add(other.dataset_id, other, "pie", dim)
        add(m.dataset_id, m, "table", d)
    return tier, cards


class Board:
    def __init__(
        self,
        db: AsyncSession,
        ctx: UserSecurityContext,
        domain: Domain,
        config: Dashboard | None,
        bundles: list[Bundle],
        session: str,
    ):
        self.db, self.ctx, self.domain, self.config = db, ctx, domain, config
        self.revision = config.revision if config else 0
        self.mode = config.mode if config else "auto"
        self.range = config.default_range_json if config else Relative().model_dump()
        self.bundles = {b.dataset.id: b for b in bundles}
        self.security = digest(
            fingerprint(ctx, session, bundles),
            fields(domain),
            tenant_id=ctx.effective_tenant_id,
        )
        self.metrics = {
            m.id: m for b in bundles for m in b.metrics if m.status in ("certified", "draft")
        }
        self.enums = {
            d.id: d
            for b in bundles
            for d in b.dimensions
            if d.value_mode == "enum"
            and not d.is_sensitive
            and not any(
                x.column_expr.lower() == d.column_expr.lower()
                and (x.is_sensitive or x.value_mode == "open_entity")
                for x in b.dimensions
            )
            and safe_column(b, d.column_expr)
            and d.enum_values_json
            and (d.metadata_json or {}).get("filterable", True)
        }
        self.times = {
            d.id: d
            for b in bundles
            for d in b.dimensions
            if d.is_time_dimension
            and b.dataset.default_time_column
            and d.column_expr.lower() == b.dataset.default_time_column.lower()
            and safe_column(b, d.column_expr)
        }
        self.groups: dict[UUID, dict[UUID, Dimension]] = {}
        self.filter_labels: dict[UUID, str] = {}
        used: set[UUID] = set()
        # Only explicitly governed, identical standard vocabularies may share a filter.
        for mapping in (config.bindings_json if config else {}).get("filters", []):
            members: dict[UUID, Dimension] = {}
            for item in mapping["members"]:
                ds_id = UUID(item["dataset_id"])
                if ds_id not in self.bundles:
                    continue
                member = self.enums.get(UUID(item["dimension_id"]))
                if (
                    not member
                    or member.dataset_id != ds_id
                    or ds_id in members
                    or member.id in used
                ):
                    raise invalid()
                members[ds_id] = member
            if not members:
                continue
            anchor = next(iter(members.values()))
            if any(
                d.data_type != anchor.data_type
                or set(d.enum_values_json) != set(anchor.enum_values_json)
                for d in members.values()
            ):
                raise invalid()
            used.update(d.id for d in members.values())
            self.groups[anchor.id] = members
            self.filter_labels[anchor.id] = mapping["label"]
        for d in self.enums.values():
            if d.id not in used:
                self.groups[d.id] = {d.dataset_id: d}
                self.filter_labels[d.id] = self.bundles[d.dataset_id].dataset.name + " · " + d.name
        order = sorted(self.groups, key=lambda k: (-len(self.groups[k]), self.enums[k].code, k))
        self.groups = {k: self.groups[k] for k in order[:3]}
        self.edit = False
        self.dev = can_view_dev_trace(ctx)
        self.tier, self.cards = automatic(bundles, list(self.enums.values()))

    def check(self, c: Card) -> None:
        b = self.bundles.get(c.dataset_id)
        m = self.metrics.get(c.metric_id) if c.metric_id else None
        if (
            not b
            or (c.kind == "metric") != (c.metric_id is not None)
            or (c.metric_id and (not m or m.dataset_id != c.dataset_id))
        ):
            raise invalid()
        if c.title and self.public_text(c.title) != c.title:
            raise invalid()
        if c.chart_type != "kpi" and not supports_group(m):
            raise invalid()
        if c.chart_type == "line" and not safe_column(b, b.dataset.default_time_column):
            raise invalid()
        if bool(c.options.dimension_ids) != (c.chart_type in ("bar", "pie", "table")):
            raise invalid()
        for key in c.options.dimension_ids:
            if key not in self.enums or self.enums[key].dataset_id != c.dataset_id:
                raise invalid()
        t = c.options.time_dimension_id
        if t and (
            c.chart_type != "line"
            or t not in self.times
            or self.times[t].dataset_id != c.dataset_id
        ):
            raise invalid()

    def key(self, c: Card) -> str:
        return (
            str(c.id)
            if c.id
            else digest(
                self.domain.id,
                c.model_dump(mode="json"),
                tenant_id=self.ctx.effective_tenant_id,
            )[:32]
        )

    @cached_property
    def token(self) -> str:
        return digest(
            self.security,
            self.domain.id,
            self.revision,
            self.range,
            self.config.bindings_json if self.config else {},
            [c.model_dump(mode="json") for c in self.cards],
            tenant_id=self.ctx.effective_tenant_id,
        )

    def selection(self, token: str, ids: list[UUID]) -> list[Bundle]:
        if token != self.token:
            raise ConflictError("布局或授权已变化，请重载", code="LAYOUT_STALE")
        if not set(ids) <= self.bundles.keys():
            raise invalid()
        return [b for key, b in self.bundles.items() if not ids or key in ids]

    def reason(self) -> str:
        if self.domain.no_egress:
            return "本域禁止数据外发"
        if any(
            b.no_egress
            or any(x.no_egress for x in b.metrics)
            or any((rule.metadata_json or {}).get("no_egress") for rule in b.business_rules)
            or any(d.no_egress for d in b.dimensions)
            for b in self.bundles.values()
        ):
            return "所选指标包含禁止外发的口径"
        return ""

    def public_text(self, value: str) -> str:
        if any(
            re.search(
                r"(?<![a-zA-Z0-9_])" + re.escape(b.dataset.source_table) + r"(?![a-zA-Z0-9_])",
                value,
                re.I,
            )
            for b in self.bundles.values()
        ):
            return "未提供公开说明"
        if re.search(
            r"(?i)\b(select|from|join|where|insert|update|delete)\b|\b(sum|avg|count|min|max)\s*\(",
            value,
        ):
            return "未提供公开说明"
        return value

    def shell(self, c: Card) -> Json:
        m = self.metrics.get(c.metric_id) if c.metric_id else None
        b = self.bundles[c.dataset_id]
        name = m.name if m else "口径已失效" if c.metric_id else b.dataset.name + "记录数"
        suffix = {"line": "趋势", "bar": "分布", "pie": "占比", "table": "分组明细"}.get(
            c.chart_type, ""
        )
        return dict(
            card_key=self.key(c),
            dataset_id=c.dataset_id,
            metric_id=c.metric_id,
            title=self.public_text(c.title or name + suffix),
            metric_name=self.public_text(name),
            status=m.status if m else "invalid" if c.metric_id else "inventory",
            pending=pending(m),
            unit=m.unit if m else None if c.metric_id else "行",
            chart_type=c.chart_type,
            width=c.width,
            position=c.position,
            actions=["export", "drill"] + (["trace"] if self.dev else []),
        )

    def public(self, editor: bool = False) -> Json:
        if editor and not self.edit:
            raise ForbiddenError("无看板管理权限", code="DASHBOARD_FORBIDDEN")
        datasets = []
        grains = ["day", "week", "month"]
        for b in self.bundles.values():
            ds = b.dataset
            entry: Json = dict(
                id=ds.id,
                name=self.public_text(ds.name),
                timed=safe_column(b, ds.default_time_column),
            )
            for t in self.times.values():
                if t.dataset_id == ds.id and t.allowed_granularities_json:
                    grains = [g for g in grains if g in t.allowed_granularities_json]
            if editor:
                entry.update(
                    metrics=[
                        dict(
                            id=m.id,
                            name=self.public_text(m.name),
                            status=m.status,
                            groupable=supports_group(m),
                        )
                        for m in self.metrics.values()
                        if m.dataset_id == ds.id
                    ],
                    dimensions=[
                        dict(id=d.id, name=self.public_text(d.name), kind=d.value_mode)
                        for d in [*self.enums.values(), *self.times.values()]
                        if d.dataset_id == ds.id
                    ],
                )
            datasets.append(entry)
        filters = [
            dict(
                key=key,
                label=self.public_text(self.filter_labels[key]),
                dataset_id=next(iter(members)) if len(members) == 1 else None,
                applicable_keys=[self.key(c) for c in self.cards if c.dataset_id in members],
            )
            for key, members in self.groups.items()
        ]
        return dict(
            domain=dict(id=self.domain.id, code=self.domain.code, name=self.domain.name),
            revision=self.revision,
            layout_token=self.token,
            mode=self.mode,
            tier=self.tier,
            range=self.range,
            can_edit=self.edit,
            datasets=datasets,
            filters=filters,
            grains=grains,
            cards=self.cards if editor else [self.shell(c) for c in self.cards],
            ai=dict(enabled=not self.reason(), reason=self.reason()),
        )

    async def save(self, payload: Revision) -> None:
        if not self.edit:
            raise ForbiddenError("无看板管理权限", code="DASHBOARD_FORBIDDEN")
        if payload.revision != self.revision:
            raise ConflictError("布局版本冲突", code="REVISION_CONFLICT")
        tenant_id = self.ctx.effective_tenant_id
        config = self.config or Dashboard(tenant_id=tenant_id, domain_id=self.domain.id)
        config.revision = self.revision + 1
        config.updated_by = self.ctx.user_id
        config.mode = "custom" if isinstance(payload, Save) else "auto"
        config.default_range_json = (
            payload.range.model_dump(mode="json")
            if isinstance(payload, Save)
            else Relative().model_dump()
        )
        self.db.add(config)
        await self.db.flush()
        await self.db.execute(
            delete(DashboardCard).where(
                DashboardCard.tenant_id == tenant_id,
                DashboardCard.dashboard_id == config.id,
            )
        )
        if isinstance(payload, Save):
            available = {c.id for c in self.cards if c.id}
            for i, c in enumerate(payload.cards):
                self.check(c)
                if c.position != i or (c.id and c.id not in available):
                    raise invalid()
                if c.id:
                    available.remove(c.id)
                self.db.add(
                    DashboardCard(
                        tenant_id=tenant_id,
                        dashboard_id=config.id,
                        **c.model_dump(exclude={"options"}),
                        options_json=c.options.model_dump(mode="json"),
                    )
                )
        await self.db.commit()


async def load(
    db: AsyncSession,
    ctx: UserSecurityContext,
    domain_id: UUID,
    session: str,
    *,
    write: bool = False,
) -> Board:
    tenant_id = ctx.effective_tenant_id
    assert_domain_read(ctx, domain_id)
    stmt = select(Domain).where(
        Domain.tenant_id == tenant_id, Domain.id == domain_id, Domain.is_active
    )
    domain = await db.scalar(stmt.with_for_update() if write else stmt)
    if not domain:
        raise NotFoundError("业务域不可用")
    edit = await can_edit(db, ctx, domain_id)
    if write and not edit:
        raise ForbiddenError("无看板管理权限", code="DASHBOARD_FORBIDDEN")
    config = await db.scalar(
        select(Dashboard).where(Dashboard.tenant_id == tenant_id, Dashboard.domain_id == domain_id)
    )
    core = (config.bindings_json if config else {}).get("core_dataset_ids", [])
    bundles = []
    ids = await db.scalars(
        select(Dataset.id).where(
            Dataset.tenant_id == tenant_id,
            Dataset.domain_id == domain_id,
            Dataset.is_active,
            ~select(UploadedFile.id)
            .where(
                UploadedFile.tenant_id == tenant_id,
                UploadedFile.datasource_id == Dataset.datasource_id,
            )
            .exists(),
        )
    )
    for key in ids:
        try:
            b = await resolve_dataset_bundle(
                db, user_ctx=ctx, dataset_id=key, require_datasource_ready=True
            )
        except (NotFoundError, ForbiddenError):
            continue
        ds = b.dataset
        if (
            ds.domain_id != domain_id
            or not b.datasource.is_read_only
            or b.dialect not in {"postgres", "sqlite", "mysql", "clickhouse", "starrocks", "doris"}
            or any(
                (b.datasource.connection_meta_json or {}).get(k)
                for k in ("uploaded_file_id", "duckdb_path", "file_id")
            )
            or ds.base_sql
            or not ds.source_table
            or not b.build_guard_config().allowed_columns
        ):
            continue
        b.metrics.sort(key=lambda m: (m.code, m.id))
        b.dimensions.sort(key=lambda d: (d.code, d.id))
        for d in b.dimensions:
            if d.value_mode == "enum" and not d.enum_values_json:
                values = await db.scalars(
                    select(DimensionValueEntry.canonical_value)
                    .where(
                        DimensionValueEntry.tenant_id == tenant_id,
                        DimensionValueEntry.dimension_id == d.id,
                    )
                    .order_by(DimensionValueEntry.canonical_value)
                )

                set_committed_value(d, "enum_values_json", list(values))
        bundles.append(b)
    bundles.sort(
        key=lambda b: (
            core.index(str(b.dataset.id)) if str(b.dataset.id) in core else len(core),
            not b.dataset.default_time_column,
            b.dataset.code,
            b.dataset.id,
        )
    )
    board = Board(db, ctx, domain, config, bundles, session)
    board.edit = edit
    if config and config.mode == "custom":
        board.tier, board.cards = "custom", []
        rows = await db.scalars(
            select(DashboardCard)
            .where(
                DashboardCard.tenant_id == tenant_id,
                DashboardCard.dashboard_id == config.id,
            )
            .order_by(DashboardCard.position)
        )
        for row in rows:
            if row.dataset_id not in board.bundles:
                board.edit = False
                continue
            card = Card(
                **{k: getattr(row, k) for k in Card.model_fields if k != "options"},
                options=row.options_json,
            )
            board.cards.append(card)
    return board
