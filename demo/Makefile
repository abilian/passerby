# The demo on this machine, on SQLite (README.md).

# Never the shell's DATABASE_URL, which may name a real database.
DEMO_DATABASE_URL ?= sqlite:///$(CURDIR)/data/demo.sqlite3

.PHONY: run
run:  ## Run the demo on http://localhost:5000: in its first minutes, it fills in
	mkdir -p $(CURDIR)/data
	$(MAKE) -C .. tracker
	cd .. && DATABASE_URL=$(DEMO_DATABASE_URL) PUBLIC_URL=http://localhost:5000 \
		uv run --no-dev sh demo/start.sh
