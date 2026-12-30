# SpotData — local Spotify stats app. Run `make` to see targets.
.DEFAULT_GOAL := help

# Shared cross-project port allocation (sibling workspace hub).
-include ../workspace/ports.mk
-include .env

# Use the first interpreter that already has Flask; override with PYTHON=...
PYTHON ?= $(or $(shell for p in python3.13 python3.12 python3.11 python3; do \
	$$p -c "import flask" >/dev/null 2>&1 && { echo $$p; break; }; done),python3)
DB ?= $(or $(SPOTDATA_DB),../data/spotify/marcos/spotdata.db)
PORT ?= $(or $(SPOTDATA_PORT_WEB),8890)
TARGET ?=
REMOTE_DIR ?= spotdata
CONTAINER_RUNTIME ?= $(shell command -v podman 2>/dev/null || command -v docker 2>/dev/null || echo "")
COMPOSE ?= $(shell command -v docker >/dev/null 2>&1 && echo "docker compose" || echo "podman compose")
CONTAINER_IMAGE ?= spotdata:latest
REGISTRY ?= 192.168.1.114:5000
TAG ?= $(shell git rev-parse --short HEAD 2>/dev/null || echo latest)
DB_ABS := $(abspath $(DB))
DB_DIR := $(dir $(DB_ABS))
DB_NAME := $(notdir $(DB_ABS))

.PHONY: help doctor init install run sync test clean build push up down logs deploy

##@ Help

help: ## list targets and current settings
	@awk 'BEGIN{FS=":.*?## "} /^##@ /{printf "\n\033[1m%s\033[0m\n", substr($$0, 5)} /^[a-z][a-z-]*:.*?## /{printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)
	@echo ""
	@echo "  PYTHON=$(PYTHON)  DB=$(DB)  TARGET=$(TARGET)"

##@ Setup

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

##@ Functionality

run: ## start the web app on the catalogue port (override PORT=...)
	SPOTDATA_DB=$(DB_ABS) PORT=$(PORT) $(PYTHON) app.py

sync: ## run the standalone Spotify updater in the foreground
	SPOTDATA_DB=$(DB_ABS) $(PYTHON) sync.py

test: ## run the test suite
	$(PYTHON) -m unittest -v test_stats.py

##@ Build & containers

build: ## build the container image from Containerfile
	@test -n "$(CONTAINER_RUNTIME)" || { echo "no podman/docker found"; exit 1; }
	$(CONTAINER_RUNTIME) build -t $(CONTAINER_IMAGE) -f Containerfile .

push: build ## push spotdata image to the local registry
	$(CONTAINER_RUNTIME) tag $(CONTAINER_IMAGE) $(REGISTRY)/spotdata/spotdata:$(TAG)
	$(CONTAINER_RUNTIME) push $(REGISTRY)/spotdata/spotdata:$(TAG)

up: ## build and start web + updater containers detached
	@test -f .env || { echo ".env missing — run make init"; exit 1; }
	@mkdir -p "$(DB_DIR)"
	@test -f $(DB) || touch $(DB)
	PORT=$(PORT) DATA_DIR=$(DB_DIR) DB_NAME=$(DB_NAME) HOST_UID=$$(id -u) HOST_GID=$$(id -g) $(COMPOSE) up -d --build

down: ## stop and remove the compose containers
	$(COMPOSE) down

logs: ## follow output from the web + updater containers
	$(COMPOSE) logs -f

##@ Deploy

deploy: ## deploy app + database to TARGET=user@machine over SSH
	@test -n "$(TARGET)" || { echo "TARGET=user@machine is required"; exit 1; }
	@test -f .env || { echo ".env missing — run make init"; exit 1; }
	@test -f $(DB) || { echo "database not found: $(DB)"; exit 1; }
	@TARGET="$(TARGET)" REMOTE_DIR="$(REMOTE_DIR)" DB="$(DB_ABS)" PORT="$(PORT)" bash scripts/deploy.sh

##@ Maintenance

clean: ## remove caches (keeps .env, the database and .session_key)
	rm -rf __pycache__ .pytest_cache
	find . -name '*.pyc' -delete
