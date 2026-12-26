"""Semantic layer governance module: CRUD, YAML I/O, hybrid retrieval, and demo seed."""

from app.modules.semantic.retrieval import hybrid_search, trigram_similarity
from app.modules.semantic.router import router
from app.modules.semantic.seed import SALES_DEMO_YAML, seed_sales_demo_pack
from app.modules.semantic.service import SemanticService
from app.modules.semantic.yaml_io import export_domain_yaml, import_yaml_bundle, parse_yaml_bundle

__all__ = [
    "SALES_DEMO_YAML",
    "SemanticService",
    "export_domain_yaml",
    "hybrid_search",
    "import_yaml_bundle",
    "parse_yaml_bundle",
    "router",
    "seed_sales_demo_pack",
    "trigram_similarity",
]
