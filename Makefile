TAG ?= listen
CONFIG := $(HOME)/.config/articles2pod

.PHONY: run review publish test

run:
	PODCAST_DEST= && . "$(CONFIG)/publish.env" &&: "$${PODCAST_BASE_URL:?is not set in $(CONFIG)/publish.env}" && \
	  : "$${PODCAST_DEST:?is not set in $(CONFIG)/publish.env}" && \
	  INSTAPAPER_TOKEN="$$(cat "$(CONFIG)/token")" \
	  uv run articles2pod.py --instapaper "$(TAG)" --out podcast --base-url "$$PODCAST_BASE_URL" && ./publish.sh podcast

review:
	INSTAPAPER_TOKEN="$$(cat "$(CONFIG)/token")" \
	  uv run articles2pod.py --instapaper "$(TAG)" --out podcast --base-url unused --review

publish:
	./publish.sh podcast

test:
	uv run pytest
