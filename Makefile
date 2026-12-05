# SpotData — local Spotify stats app. Run `make` to see targets.
.DEFAULT_GOAL := help

# Shared cross-project port allocation (sibling workspace hub).
-include ../workspace/ports.mk

# Use the first interpreter that already has Flask; override with PYTHON=...
PYTHON ?= $(or $(shell for p in python3.13 python3.12 python3.11 python3; do \
	$$p -c "import flask" >/dev/null 2>&1 && { echo $$p; break; }; done),python3)
DB ?= spotdata.db
PORT ?= $(or $(SPOTDATA_PORT_WEB),8888)
CONTAINER_RUNTIME ?= $(shell command -v podman 2>/dev/null || command -v docker 2>/dev/null || echo "")
CONTAINER_IMAGE ?= spotdata:latest

.PHONY: help doctor init install run test clean build run-container

help: ## list targets and current settings
	@grep -hE '^[a-z][a-z-]*:.*?## ' $(MAKEFILE_LIST) | sort | \
	  awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-9s\033[0m %s\n", $$1, $$2}'
	@echo ""
	@echo "  PYTHON=$(PYTHON)  DB=$(DB)"

doctor: ## check interpreter, dependencies, .env and database
	@echo "python: $(PYTHON) ($$($(PYTHON) -V 2>&1))"
	@$(PYTHON) -c "import flask, requests" 2>/dev/null && echo "deps:   ok" || \
	  { echo "deps:   missing — run 'make install'"; exit 1; }
	@test -f .env && echo ".env:   present" || echo ".env:   missing — run 'make init'"
	@test -f $(DB) && echo "db:     $(DB) ($$(du -h $(DB) | cut -f1))" || echo "db:     not created yet"

init: ## create .env from .env.example if missing
	@test -f .env || cp .env.example .env
	@echo "edit .env, then: make doctor"

install: ## install Python dependencies
	$(PYTHON) -m pip install --user -r requirements.txt

run: ## start the app on http://127.0.0.1:8888 (override PORT=...)
	$(PYTHON) app.py

test: ## run the test suite
	$(PYTHON) -m unittest -v test_stats.py

clean: ## remove caches (keeps .env, the database and .session_key)
	rm -rf __pycache__ .pytest_cache
	find . -name '*.pyc' -delete

build: ## build the container image from Containerfile
	@test -n "$(CONTAINER_RUNTIME)" || { echo "no podman/docker found"; exit 1; }
	$(CONTAINER_RUNTIME) build -t $(CONTAINER_IMAGE) -f Containerfile .

run-container: build ## run in a container on :8888, database bind-mounted from the repo
	@test -f $(DB) || touch $(DB)
	$(CONTAINER_RUNTIME) run --rm -p $(PORT):$(PORT) \
		--env-file .env -e PORT=$(PORT) -e SPOTDATA_DB=/data/spotdata.db \
		--volume "$(CURDIR)/$(DB):/data/spotdata.db" \
		$(CONTAINER_IMAGE)
