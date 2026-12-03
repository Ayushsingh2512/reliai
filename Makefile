.PHONY: up down dev-backend dev-frontend lint test test-unit migrate

up:
	docker compose up -d

down:
	docker compose down

dev-backend:
	cd backend && uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

dev-frontend:
	cd frontend && npm run dev

lint:
	cd backend && ruff check .
	cd backend && mypy app
	npm --prefix frontend run lint

test:
	python -m pytest tests/backend

test-unit:
	python -m pytest tests/test_s1_baseline.py tests/test_detection_rule.py tests/test_correlation.py tests/test_metric_scraper.py

migrate:
	cd backend && alembic upgrade head
