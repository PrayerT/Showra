.PHONY: bootstrap api-dev worker seed test lint growth-bootstrap growth-dev growth-api-dev growth-worker growth-db-init growth-migrate growth-migration-check growth-test growth-lint growth-web-check growth-check growth-smoke web-install web-dev-admin web-dev-growth web-dev-showroom infra-up infra-down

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

growth-worker:
	cd services/growth_api && uv run celery -A config worker -l info

growth-db-init:
	@if ! docker compose -f infra/docker/compose.yaml exec -T postgres psql -U showra -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='showra_growth'" | grep -q 1; then \
		docker compose -f infra/docker/compose.yaml exec -T postgres createdb -U showra -O showra showra_growth; \
	fi

growth-migrate:
	uv run --project services/growth_api python services/growth_api/manage.py migrate

growth-migration-check:
	uv run --project services/growth_api python services/growth_api/manage.py makemigrations --check --dry-run --settings=config.test_settings

seed:
	uv run --project services/api python services/api/manage.py seed_demo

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

growth-check: growth-bootstrap growth-lint growth-migration-check growth-test growth-web-check

growth-smoke:
	./scripts/growth/smoke.sh

web-install:
	npm install

web-dev-admin:
	npm run dev:admin

web-dev-growth:
	npm run dev:growth

web-dev-showroom:
	npm run dev:showroom

infra-up:
	docker compose -f infra/docker/compose.yaml up -d --wait
	$(MAKE) growth-db-init

infra-down:
	docker compose -f infra/docker/compose.yaml down
