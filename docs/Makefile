# Abilian Analytics documentation (Zensical)

ZENSICAL := uv run zensical
STATIC := ../src/app/web/static

.PHONY: help build serve deploy clean assets

help:
	@echo "make build   - build the site into site/"
	@echo "make serve   - serve it locally, rebuilt as you edit"
	@echo "make deploy  - build, then deploy it to Hop3 (analytics.lab.abilian.com)"
	@echo "make clean   - remove what the build made"

# What the site takes from the rest of the repository, copied rather than
# duplicated in git: the changelog, and the app's logo, icon and font.
assets:
	mkdir -p src/assets/fonts
	cp $(STATIC)/abilian-mark.png $(STATIC)/favicon.png src/assets/
	cp $(STATIC)/fonts/figtree.woff2 $(STATIC)/fonts/OFL-figtree.txt src/assets/fonts/
	cp ../CHANGES.md src/reference/changelog.md

build: assets
	$(ZENSICAL) build --clean

serve: assets
	$(ZENSICAL) serve --open

deploy: build
	hop3 deploy

clean:
	rm -rf site/ .cache/ src/assets/ src/reference/changelog.md
