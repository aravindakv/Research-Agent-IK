# research-agent-ik — common tasks. `make help` lists them.
CORPUS ?= $(HOME)/research-data
SMALL  = --jira 300 --wiki 30 --meetings 45 --products 12 --roadmaps 12 --reports 30 --signals 40 --services 12 --pipelines 30

help:            ## list targets
	@grep -E '^[a-z-]+:.*##' Makefile | sed 's/:.*##/\t/'

data-small:      ## generate a small corpus (seconds) into $(CORPUS)
	python datagen/generate.py --out $(CORPUS) --seed 42 $(SMALL)

data:            ## generate the full corpus (Stage 2 sizes) incl. Wikipedia background
	python datagen/generate.py --out $(CORPUS) --seed 42 --fetch-wikipedia

up:              ## build and start the whole stack in Docker
	docker compose up -d --build

down:            ## stop the stack (keeps volumes)
	docker compose down

reset:           ## stop and delete Postgres/Redis volumes (re-runs migrations next start)
	docker compose down -v

ingest:          ## queue every corpus file for ingestion
	curl -s -X POST localhost:8400/admin/ingest/scan -H 'X-Admin-Token: dev-admin' -H 'content-type: application/json' -d '{}'

ingest-status:   ## show ingestion progress
	curl -s localhost:8400/admin/ingest/status -H 'X-Admin-Token: dev-admin'

unit:            ## unit tests (no services needed)
	python -m pytest -q libs/llmcore/tests tests/unit

it:              ## integration tests against the running stack (LLM_PROVIDER=fake)
	CORPUS_ROOT=$(CORPUS) python -m pytest -q tests/integration

test: unit it    ## everything

local-up:        ## run services without Docker (local Postgres + Redis)
	CORPUS_ROOT=$(CORPUS) scripts/run_local.sh start

local-down:      ## stop services started with local-up
	scripts/run_local.sh stop

.PHONY: help data-small data up down reset ingest ingest-status unit it test local-up local-down models claude-check claude contract

models:          ## download the local embedding model once, before the first ingest (EMBED_PROVIDER=fastembed)
	docker compose run --rm ingestion python -c "from llmcore.providers import FastEmbedProvider; FastEmbedProvider(); print('model ready')"

claude-check:    ## check Claude Code and your subscription login (LLM_PROVIDER=claude-plan)
	scripts/claude.sh --check

claude:          ## run the Claude subscription bridge; keep it open while you use the system
	scripts/claude.sh

contract:        ## run the real Claude Code against a local imitation API (no call leaves the computer)
	CLAUDE_BIN=$$(command -v claude) python -m pytest -q tests/contract