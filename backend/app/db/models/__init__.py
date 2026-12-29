"""Aggregate ORM model exports so Alembic metadata discovers every table."""

from app.db.base import Base
from app.db.models.access import AccessChange, AccessState
from app.db.models.audit import LLMEgressAudit, QueryTrace, QueryTraceStep
from app.db.models.auth import RefreshToken, Role, User, UserRole
from app.db.models.chat import ChatMessage, ChatSession
from app.db.models.dashboards import Dashboard, DashboardCard
from app.db.models.datasources import DataSource, UploadedFile
from app.db.models.eval import EvalCase, EvalDataset, EvalRun, EvalRunItem, UserFeedback
from app.db.models.governance import CLSPolicy, DomainPermission, RLSPolicy
from app.db.models.semantic import (
    BusinessRule,
    Dataset,
    Dimension,
    DimensionValueEntry,
    Domain,
    GoldenSQL,
    Metric,
    SemanticEmbedding,
    SemanticEmbeddingProfile,
    TableCatalogEntry,
)
from app.db.models.tenant import (
    DEFAULT_TENANT_CODE,
    DEFAULT_TENANT_ID,
    DEFAULT_TENANT_NAME,
    Tenant,
)

__all__ = [
    "DEFAULT_TENANT_CODE",
    "DEFAULT_TENANT_ID",
    "DEFAULT_TENANT_NAME",
    "AccessChange",
    "AccessState",
    "Base",
    "BusinessRule",
    "CLSPolicy",
    "ChatMessage",
    "ChatSession",
    "Dashboard",
    "DashboardCard",
    "DataSource",
    "Dataset",
    "Dimension",
    "DimensionValueEntry",
    "Domain",
    "DomainPermission",
    "EvalCase",
    "EvalDataset",
    "EvalRun",
    "EvalRunItem",
    "GoldenSQL",
    "LLMEgressAudit",
    "Metric",
    "QueryTrace",
    "QueryTraceStep",
    "RLSPolicy",
    "RefreshToken",
    "Role",
    "SemanticEmbedding",
    "SemanticEmbeddingProfile",
    "TableCatalogEntry",
    "Tenant",
    "UploadedFile",
    "User",
    "UserFeedback",
    "UserRole",
]
