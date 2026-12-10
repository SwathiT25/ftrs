# Common tasks. `make help` lists them.
COMPOSE ?= docker compose
PY      ?= python3

.PHONY: help build up down restart logs ps health test shell

help:           ## list the commands
	@grep -E '^[a-z]+:.*##' $(MAKEFILE_LIST) | sed -E 's/:.*##/\t/'

build:          ## build the image
	$(COMPOSE) build

up:             ## start the API, UI and the daily scheduler
	$(COMPOSE) up -d --build

down:           ## stop everything (data and outputs are untouched)
	$(COMPOSE) down

restart:        ## restart the backend (applies .env changes)
	$(COMPOSE) restart backend

logs:           ## follow the backend log
	$(COMPOSE) logs -f --tail=100 backend

ps:             ## container status
	$(COMPOSE) ps

health:         ## API health + daily pipeline status
	@curl -fsS localhost:8099/health && echo
	@curl -fsS localhost:8099/api/v1/auto-pipeline/status | $(PY) -m json.tool | head -30

test:           ## unit tests (needs requirements-dev.txt)
	PYTHONPATH=service $(PY) -m pytest service/tests -q

shell:          ## a shell inside the backend container
	$(COMPOSE) exec backend bash
