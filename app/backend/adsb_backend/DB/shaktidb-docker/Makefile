.DEFAULT_GOAL := help
SHELL := /bin/bash
COMPOSE := docker compose

.PHONY: help env build up down logs psql health ps backup restore destroy verify

help: ## Show this help
	@grep -hE '^[a-z-]+:.*?## ' $(MAKEFILE_LIST) | \
		awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'

env: ## Create .env from the template with a generated password
	@test ! -f .env || { echo ".env already exists; not overwriting"; exit 1; }
	@cp .env.example .env
	@pw=$$(openssl rand -base64 24 | tr -d '/=+'); \
		sed -i "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$$pw|" .env
	@echo "Wrote .env with a generated password."

build: ## Build the image
	$(COMPOSE) build

up: ## Start in the background
	$(COMPOSE) up -d

down: ## Stop and remove the container (data survives)
	$(COMPOSE) down

logs: ## Follow logs
	$(COMPOSE) logs -f shaktidb

ps: ## Show status
	$(COMPOSE) ps

psql: ## Open a psql shell
	$(COMPOSE) exec shaktidb psql -U "$${POSTGRES_USER:-shakti}" -d "$${POSTGRES_DB:-shaktidb}"

health: ## Print health status
	@docker inspect --format '{{.State.Health.Status}}' "$${SHAKTIDB_CONTAINER:-shaktidb}"

verify: ## Check server version and pgvector
	@$(COMPOSE) exec -T shaktidb psql -U "$${POSTGRES_USER:-shakti}" -d "$${POSTGRES_DB:-shaktidb}" \
		-c 'SELECT version();' \
		-c "SELECT extname, extversion FROM pg_extension ORDER BY extname;"

backup: ## Dump to backup-<timestamp>.sql.gz
	@f=backup-$$(date +%Y%m%d-%H%M%S).sql.gz; \
		$(COMPOSE) exec -T shaktidb pg_dump -U "$${POSTGRES_USER:-shakti}" \
			-d "$${POSTGRES_DB:-shaktidb}" --clean --if-exists | gzip > $$f; \
		echo "wrote $$f"

restore: ## Restore from FILE=backup.sql.gz
	@test -n "$(FILE)" || { echo "usage: make restore FILE=backup-....sql.gz"; exit 1; }
	@gunzip -c "$(FILE)" | $(COMPOSE) exec -T shaktidb \
		psql -v ON_ERROR_STOP=1 -U "$${POSTGRES_USER:-shakti}" -d "$${POSTGRES_DB:-shaktidb}"

destroy: ## Stop and DELETE ALL DATA
	@read -p "This deletes the data volume permanently. Type 'yes': " c; \
		[ "$$c" = yes ] || exit 1
	$(COMPOSE) down -v
