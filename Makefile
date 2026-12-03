.PHONY: all test test-postgres-docker test-oldest build format check lint clean tracker
.PHONY: run develop install db-upgrade seed-db test-randomly audit doc screenshots diagrams chromium tidy update-deps deploy

PKG=app
# For `make screenshots` alone: not a dependency of the app or its tests.
PLAYWRIGHT=playwright==1.65.2

# The app has no default database. Local development runs on SQLite; set
# DATABASE_URL in the environment to use another one.
run db-upgrade seed-db: export DATABASE_URL ?= sqlite:///data/db.sqlite3
# Development mode: the demo page, and no check of SECRET_KEY's strength.
run: export DEBUG ?= true
run: export HOST ?= 0.0.0.0

all: test lint

# The tracker the app serves at /t.js: static/t.js minified, by esbuild at a
# pinned version (Node 18 or later). Not committed: the app doesn't start
# without it. Built here, by Hop3's before-build and in the test image.
TRACKER = src/passerby/web/static/t
ESBUILD = npx --yes esbuild@0.28.2

## Minify the tracker, when its source has changed
tracker: $(TRACKER).min.js

$(TRACKER).min.js: $(TRACKER).js
	$(ESBUILD) $< --minify --log-level=warning --outfile=$@ \
		--banner:js="// Passerby's tracker, minified. Its source says what it sends: /static/t.js"

check: lint

lint:
	uv run --active ruff check
	uv run --active ruff format --check
	@make typecheck
	@make typecheck-tests

typecheck:
	uv run --active ty check src
	uv run --active pyrefly check src
	uv run --active zuban check src
	uv run --active mypy src

typecheck-tests:
	uv run --active ty check tests
	uv run --active pyrefly check tests
	uv run --active zuban check tests
	# uv run --active mypy tests

format:
	uv run --active ruff format src tests
	uv run --active ruff check src tests --fix
	uv run --active ruff format src tests

test: tracker
	uv run --active pytest

## Apply database migrations
db-upgrade:
	uv run --active passerby db upgrade

# A project name per run, so that several runs on one Docker host don't
# share a database. CI adds compose files through DOCKER_TESTS_EXTRA, and
# runs Compose as a Docker plugin (DOCKER_COMPOSE="docker compose").
DOCKER_COMPOSE ?= docker-compose
DOCKER_TESTS = $(DOCKER_COMPOSE) -p passerby-tests-$$$$ \
	-f tests/docker/compose.yaml $(DOCKER_TESTS_EXTRA)

## Run the tests on PostgreSQL, all in Docker (tests/docker)
test-postgres-docker:
	$(DOCKER_TESTS) run --rm --build tests-postgres; status=$$?; \
	$(DOCKER_TESTS) down -v; exit $$status

## Run the tests on the oldest Python the app supports (requires-python),
## in an environment of its own: what works on ours may not work there.
## CI does the same through nox (noxfile.py), on each Python it lists
test-oldest: tracker
	UV_PROJECT_ENVIRONMENT=.venv-oldest uv run --python 3.12.4 pytest

test-cov: tracker
	uv run --active pytest --cov=$(PKG) --cov-report=html --cov-report=term tests

clean:
	rm -rf .pytest_cache .ruff_cache dist build __pycache__ .mypy_cache \
		.coverage htmlcov .coverage.* *.egg-info
	rm -rf docs/site
	adt clean

build: clean tracker
	uv build

publish: build
	uv publish

#
# Project-specific tasks
#

## Run the development server: the web app and the background jobs, in one
## process, restarted when a file under src/ changes
run: db-upgrade tracker
	uv run watchfiles --filter python "passerby serve" src

## Install development dependencies and pre-commit hook
develop: install-deps tracker activate-pre-commit configure-git

install-deps:
	@echo "--> Installing dependencies"
	uv sync

activate-pre-commit:
	@echo "--> Activating pre-commit hook"
	pre-commit install

configure-git:
	@echo "--> Configuring git"
	git config branch.autosetuprebase always

## Install project
install:
	uv sync

## Seed database with admin user and demo service
seed-db:
	uv run python scripts/seed_db.py

## Run python tests in random order
test-randomly: tracker
	@echo "--> Running Python tests in random order"
	uv run pytest
	@echo ""

## Run a security audit
audit:
	uv run pip-audit

## Build the documentation site (docs/, Zensical)
doc:
	$(MAKE) -C docs build

## Serve the documentation locally, rebuilt as you edit
doc-serve:
	$(MAKE) -C docs serve

## Deploy the documentation site to Hop3
doc-deploy:
	$(MAKE) -C docs deploy

## Take the docs' screenshots again, on the demo's data (a few minutes)
screenshots: chromium
	uv run --with $(PLAYWRIGHT) python scripts/screenshots.py

## Draw the docs' diagrams again, from docs/diagrams/*.mmd
diagrams: chromium
	uv run --with $(PLAYWRIGHT) python scripts/diagrams.py

# The browser both draw with; nothing to do once it's there.
chromium:
	uv run --with $(PLAYWRIGHT) playwright install chromium

## Cleanup harder
tidy: clean
	rm -rf .nox .tox instance

## Update dependencies
update-deps:
	uv sync --upgrade
	uv export > requirements.txt
	pre-commit autoupdate

## Deploy to Piku
deploy:
	hop3 deploy
