PY := .venv/bin/python
PIP := .venv/bin/pip

.PHONY: install fixtures test smoke lint build dev-api run clean

install:
	python3.12 -m venv .venv
	$(PIP) install -r backend/requirements-dev.txt

fixtures:
	$(PY) scripts/generate_fixtures.py --out fixtures

test:
	$(PY) -m pytest

smoke:
	$(PY) scripts/smoke_test.py

lint:
	.venv/bin/ruff check backend scripts

build:
	cd frontend && npm ci && npm run build

dev-api:
	K1_DATA_HOME=./data .venv/bin/uvicorn k1data.main:app --app-dir backend --host 127.0.0.1 --port 8000 --reload

run:
	K1_DATA_HOME=./data .venv/bin/uvicorn k1data.main:app --app-dir backend --host 127.0.0.1 --port 8000

clean:
	rm -rf .pytest_cache .ruff_cache backend/k1data/__pycache__ backend/tests/__pycache__
