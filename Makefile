.PHONY: help dev-infra dev-infra-down migrate migrate-create lint typecheck test check backend-dev worker-dev

PYTHON ?= backend/.venv/bin/python
UV ?= uv
BACKEND_DIR ?= backend

help: ## 显示可用命令
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

dev-infra: ## 启动本地基础设施 (PostgreSQL 16 + pgvector, Redis 7)
	docker compose -f deploy/docker-compose.yml up -d postgres redis

dev-infra-down: ## 停止本地基础设施
	docker compose -f deploy/docker-compose.yml down

migrate: ## 执行 Alembic 数据库迁移到最新版本
	cd $(BACKEND_DIR) && alembic upgrade head

migrate-create: ## 创建新迁移脚本 (用法: make migrate-create MSG="add foo")
	cd $(BACKEND_DIR) && alembic revision --autogenerate -m "$(MSG)"

backend-dev: ## 启动 FastAPI 开发服务
	cd $(BACKEND_DIR) && uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

worker-dev: ## 启动 ARQ 异步任务 Worker（待 M1 后续 Worker 实现）
	cd $(BACKEND_DIR) && arq app.modules.worker.settings.WorkerSettings

lint: ## 运行 Ruff 代码检查与格式校验
	cd $(BACKEND_DIR) && ruff check app tests alembic && ruff format --check app tests alembic

typecheck: ## 运行 Mypy 静态类型检查
	cd $(BACKEND_DIR) && mypy app

test: ## 运行后端自动化测试
	cd $(BACKEND_DIR) && pytest -q

check: lint typecheck test ## 一键运行 lint + typecheck + test
