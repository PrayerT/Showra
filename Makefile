.PHONY: bootstrap api-dev worker seed test lint growth-bootstrap growth-dev growth-api-dev growth-worker growth-agent-worker growth-agent-worker-health growth-agent-worker-stop growth-agent-worker-recovery-check growth-company-worker growth-company-worker-health growth-company-worker-stop growth-live-research-worker growth-live-research-worker-health growth-db-init growth-mode-role-init growth-mode-isolation-check growth-slice5a-fresh-acceptance growth-slice5b-multitenant-acceptance growth-temporal-db-init growth-temporal-namespace-init growth-temporal-up growth-temporal-stop growth-migrate growth-migration-check growth-test growth-lint growth-web-check growth-infra-check growth-check growth-smoke growth-runtime-smoke growth-runtime-replay growth-runtime-check tanchi-install tanchi-migrate tanchi-dev tanchi-api-dev tanchi-web-dev tanchi-seed tanchi-check web-install web-dev-admin web-dev-growth web-dev-showroom infra-up infra-down seed-accelerator mcp-dev demo-accelerator-inquiry

bootstrap:
	uv sync --project services/api --all-groups
	uv sync --project services/growth_api --all-groups
	npm install
	cd apps/mobile_flutter && flutter pub get

api-dev:
	cd services/api && uv run uvicorn config.asgi:application --host 0.0.0.0 --port 8000 --reload

worker:
	cd services/api && uv run celery -A config worker -l info

growth-bootstrap:
	uv sync --project services/growth_api --all-groups
	npm install

growth-dev:
	./scripts/growth/dev.sh

growth-api-dev:
	cd services/growth_api && uv run uvicorn config.asgi:application --host 0.0.0.0 --port 8001 --reload

# ─────────────────────────────────────────────────────────────
# 旧 Growth 自研轮询编排 —— 已废弃（DEPRECATED）
# 由 tanchi（services/tanchi）的 BullMQ 队列 + repeatable job 取代。
# 以下 Temporal worker 长轮询 + Celery beat 周期调度仅保留作为历史参考，
# 不再作为获客运行时使用；勿在新的业务链路中依赖。
# ─────────────────────────────────────────────────────────────
growth-worker:
	cd services/growth_api && uv run celery -A config worker -B -l info

growth-agent-worker:
	./scripts/growth/agent-worker.sh run

growth-agent-worker-health:
	./scripts/growth/agent-worker.sh health

growth-agent-worker-stop:
	./scripts/growth/agent-worker.sh stop

growth-agent-worker-recovery-check:
	./scripts/growth/worker-recovery-check.sh
	uv run --project services/growth_api python services/growth_api/manage.py replay_growth_runtime_history --all-bindings

growth-company-worker:
	./scripts/growth/company-worker.sh run

growth-company-worker-health:
	./scripts/growth/company-worker.sh health

growth-company-worker-stop:
	./scripts/growth/company-worker.sh stop

growth-live-research-worker:
	./scripts/growth/live-research-worker.sh run

growth-live-research-worker-health:
	./scripts/growth/live-research-worker.sh health

growth-db-init:
	@if ! docker compose -f infra/docker/compose.yaml exec -T postgres psql -U showra -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='showra_growth'" | grep -q 1; then \
		docker compose -f infra/docker/compose.yaml exec -T postgres createdb -U showra -O showra showra_growth; \
	fi
	$(MAKE) growth-mode-role-init

growth-mode-role-init:
	./scripts/growth/growth-mode-role-init.sh

growth-mode-isolation-check:
	./scripts/growth/check-mode-isolation.sh

growth-slice5a-fresh-acceptance:
	./scripts/growth/verify-slice5a-fresh-acceptance.sh

growth-slice5b-multitenant-acceptance:
	./scripts/growth/verify-slice5b-multitenant-acceptance.sh

growth-temporal-db-init:
	./scripts/growth/temporal-db-init.sh

growth-temporal-namespace-init:
	./scripts/growth/temporal-namespace-init.sh

growth-temporal-up:
	./scripts/growth/temporal-up.sh

growth-temporal-stop:
	docker compose -f infra/docker/compose.yaml stop temporal

growth-migrate: growth-mode-role-init
	uv run --project services/growth_api python services/growth_api/manage.py migrate

growth-migration-check:
	uv run --project services/growth_api python services/growth_api/manage.py makemigrations --check --dry-run --settings=config.test_settings

seed:
	uv run --project services/api python services/api/manage.py seed_demo

seed-accelerator:
	SHOWRA_MODEL_PROVIDER=mock SHOWRA_CELERY_EAGER=1 uv run --project services/api python services/api/manage.py migrate
	SHOWRA_MODEL_PROVIDER=mock SHOWRA_CELERY_EAGER=1 uv run --project services/api python services/api/manage.py seed_accelerator_demo

mcp-dev:
	SHOWRA_MODEL_PROVIDER=mock SHOWRA_MCP_ORGANIZATION_SLUG=$${SHOWRA_MCP_ORGANIZATION_SLUG:-lumenfilm} uv run --project services/api python services/mcp/server.py

demo-accelerator-inquiry:
	SHOWRA_MODEL_PROVIDER=mock uv run --project services/api python services/api/manage.py mcp_demo_inquiry

test:
	cd services/api && uv run pytest tests
	cd services/growth_api && uv run pytest tests
	npm run typecheck:web
	npm run test:web
	cd apps/mobile_flutter && flutter test

lint:
	uv run --project services/api ruff check services/api
	uv run --project services/api ruff format --check services/api
	uv run --project services/growth_api ruff check services/growth_api
	uv run --project services/growth_api ruff format --check services/growth_api

growth-test:
	cd services/growth_api && uv run pytest tests

growth-lint:
	uv run --project services/growth_api ruff check services/growth_api
	uv run --project services/growth_api ruff format --check services/growth_api

growth-web-check:
	npm run typecheck --workspace @showra/growth-web
	npm run test --workspace @showra/growth-web
	npm run build --workspace @showra/growth-web

growth-infra-check:
	docker compose -f infra/docker/compose.yaml config --quiet
	docker compose -f infra/docker/compose.yaml -f infra/docker/compose.temporal-local.yaml config --quiet
	bash -n scripts/growth/*.sh

growth-check: growth-bootstrap growth-infra-check growth-lint growth-migration-check growth-test growth-web-check

growth-smoke:
	./scripts/growth/smoke.sh

growth-runtime-smoke:
	GROWTH_SUPERVISOR_CONTINUE_AS_NEW_EVERY=1 uv run --project services/growth_api python services/growth_api/manage.py run_growth_runtime_probe_smoke

growth-runtime-replay:
	uv run --project services/growth_api python services/growth_api/manage.py replay_growth_runtime_history --latest

growth-runtime-check: growth-mode-isolation-check growth-agent-worker-health growth-company-worker-health growth-live-research-worker-health growth-runtime-smoke
	uv run --project services/growth_api python services/growth_api/manage.py replay_growth_runtime_history --all-bindings

web-install:
	npm install

web-dev-admin:
	npm run dev:admin

web-dev-growth:
	npm run dev:growth

web-dev-showroom:
	npm run dev:showroom

# ─────────────────────────────────────────────────────────────
# tanchi（新 Growth 替换，独立部署单元，Bun 技术栈）
# 详见 services/tanchi/README-demo.md 与 services/tanchi/CLAUDE.md
# ─────────────────────────────────────────────────────────────
tanchi-install:
	cd services/tanchi && bun install

tanchi-migrate:
	cd services/tanchi && bun run --filter @app/api migrate

tanchi-dev:
	cd services/tanchi && bun run dev

tanchi-api-dev:
	cd services/tanchi/apps/api && bun --env-file=../../.env src/index.ts

tanchi-web-dev:
	cd services/tanchi/apps/web && bun run dev

tanchi-seed:
	cd services/tanchi && python3 bridge/extract-seed.py && python3 bridge/seed-tanchi.py

tanchi-check:
	cd services/tanchi && bun run typecheck && bun run test

infra-up:
	docker compose -f infra/docker/compose.yaml up -d --wait postgres redis
	$(MAKE) growth-db-init
	$(MAKE) growth-temporal-up

infra-down:
	docker compose -f infra/docker/compose.yaml down
