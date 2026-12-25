# PlantGraph commands. `make help` lists them.
# Only Docker is needed, except for `make test` and `make evaluate`, which also
# need Python 3.12 on this computer.

PROFILE ?= small
SEED ?= 42
PYTHON ?= python3.12
VENV := .venv/bin

export PROFILE SEED
export HOST_UID := $(shell id -u)
export HOST_GID := $(shell id -g)

RUN := docker compose run --rm --quiet-pull
PIPELINE := $(RUN) pipeline python -m plantgraph
DATA = data/$(PROFILE)-$(SEED)

.DEFAULT_GOAL := help
.PHONY: help up demo full test lint evaluate benchmark down clean build-image data

help: ## Show this list
	@grep -E '^[a-z-]+:.*##' Makefile | sed -E 's/^([a-z-]+):[^#]*## /  make \1|/' | column -t -s '|'

.env:
	cp .env.example .env

build-image: .env
	docker compose build --quiet api

data: build-image
	@mkdir -p data ground_truth results
	$(RUN) generator python -m generator --profile $(PROFILE) --seed $(SEED)

up: build-image ## Start Postgres, the MQTT broker, the historian and the API
	@mkdir -p data ground_truth results
	docker compose up -d --wait
	@echo "API documentation: http://127.0.0.1:8000/docs"

demo: ## Small data, all three sources, end to end (asks before deleting data)
	@$(MAKE) --no-print-directory PROFILE=small SEED=42 _demo

_demo: data up
	@echo; echo "=== Start with an empty database"
	$(PIPELINE) reset-db $(if $(YES),--yes)
	@echo; echo "=== Alarms over MQTT, some of them delivered twice"
	$(PIPELINE) alarms --idle-seconds 1 --discard-waiting
	$(RUN) pipeline python -m sources.alarm_publisher $(DATA) --repeat-every 20
	$(PIPELINE) alarms --idle-seconds 2
	@echo; echo "=== Assets and work orders from CSV files"
	$(PIPELINE) files $(DATA)
	@echo; echo "=== Readings over REST, as if it were noon"
	$(PIPELINE) historian --as-of 2026-11-01T12:00
	$(PIPELINE) build
	@echo; echo "=== One day later: only new and late rows are loaded"
	$(PIPELINE) historian --as-of 2026-11-02T20:00
	$(PIPELINE) build
	@echo; echo "=== Run it again: nothing is new"
	$(PIPELINE) historian --as-of 2026-11-02T20:00
	$(PIPELINE) build
	@echo; echo "=== Result"
	$(PIPELINE) status
	$(PIPELINE) review list --limit 2
	@echo; $(RUN) pipeline python -m sources.demo_client
	@echo; echo "Done. Try the API: http://127.0.0.1:8000/docs"

full: ## Full data, 21.6 million readings (asks before deleting data)
	@$(MAKE) --no-print-directory PROFILE=full SEED=$(SEED) _full

_full: data up
	$(PIPELINE) reset-db $(if $(YES),--yes)
	$(PIPELINE) alarms --idle-seconds 1 --discard-waiting
	$(RUN) pipeline python -m sources.alarm_publisher $(DATA) --repeat-every 100
	$(PIPELINE) alarms --idle-seconds 3
	$(PIPELINE) files $(DATA) --readings
	$(PIPELINE) build
	$(PIPELINE) status

$(VENV)/pytest: requirements.txt requirements-dev.txt
	$(PYTHON) -m venv .venv
	$(VENV)/pip install --quiet --upgrade pip
	$(VENV)/pip install --quiet -r requirements-dev.txt
	@touch $(VENV)/pytest

lint: $(VENV)/pytest ## Check code style
	$(VENV)/ruff check .
	$(VENV)/ruff format --check .

test: lint ## Run all tests (starts its own Postgres and MQTT broker)
	$(VENV)/pytest -n 4

evaluate: lint build-image ## Measure everything on seed 2027 and write results/
	$(VENV)/pytest -n 4 -m "not published" --junitxml=results/test-report.xml
	docker compose up -d --wait postgres mosquitto
	@GIT_COMMIT="$$(git rev-parse --short HEAD)$$(git diff --quiet HEAD -- . ':!results' || echo ' plus uncommitted changes')" \
	 HOST_HARDWARE="$$(sh docker/hardware.sh)" \
	 $(RUN) evaluation python -m evaluation --profile full --seed $(or $(EVAL_SEED),2027) \
	   --tests results/test-report.xml $(if $(OUT),--out $(OUT))

benchmark: build-image ## Repeat only the query benchmark on the data of `make evaluate`
	docker compose up -d --wait postgres
	$(RUN) evaluation python -m evaluation --benchmark-only

down: ## Stop everything, keep the data
	docker compose --profile tools down

clean: ## Stop everything and DELETE the database and the generated files (asks first)
	@echo "WARNING: this deletes the PlantGraph database (with review decisions), data/ and ground_truth/."
	@printf "Type 'yes' to continue: "; read answer; [ "$$answer" = yes ] || { echo "Stopped. Nothing was deleted."; exit 1; }
	docker compose --profile tools down --volumes
	rm -rf data ground_truth
