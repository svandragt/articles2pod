# AGENTS.md

This file provides guidance to coding agents when working with code in this repository.

## What this is

`articles2pod.py` is a single-file proof of concept. It fetches web articles, reads them aloud with the Kokoro text-to-speech model, writes one MP3 per article and builds a podcast RSS feed.

## Commands

```sh
uv sync                                    # install dependencies from uv.lock
uv run articles2pod.py URL [URL ...] --out ./podcast --base-url https://example.com/podcast
INSTAPAPER_TOKEN=... uv run articles2pod.py --instapaper listen --out ./podcast --base-url https://example.com/podcast
uv run pytest                              # tests; no network, no Kokoro model
make run                                   # Instapaper tag listen (TAG=...), then publish.sh
make review                                # write each new bookmark's text to podcast/review/ to edit
make publish                               # upload ./podcast only
make test                                  # same as uv run pytest
```

`--instapaper TAG` adds every Instapaper bookmark tagged `TAG` to the run, besides any URLs, and archives each bookmark it turns into an episode, replacing the tag `TAG` with `TAG-archived`. It reads the token from `INSTAPAPER_TOKEN`, which you create at https://www.instapaper.com/developers/applications ("Generate access token"). URL-only runs need no token.

The only system requirement is `ffmpeg`. The `espeakng-loader` package bundles espeak-ng. The project has no linter configuration.

## How it works

The pipeline runs in this order: `fetch_article` (trafilatura extracts the title, author and text), then `synthesise` (Kokoro), then `write_mp3` (ffmpeg, 64 kbit/s mono), then `write_feed` (RSS with iTunes tags).

- **Instapaper:** `instapaper.py` is a standard-library client for the Instapaper API: `tagged`, `parse`, `archive` and `retag`. A bookmark job uses the HTML from `parse`, turned into one line per block element by `instapaper.text`, not a fetch of its URL. `instapaper.text` also drops `nav`, `aside`, `footer`, `form`, `button`, `table` and `figure` elements (a figure usually holds an image, a chart or an infographic, which reads as noise; a quote, pull quote or code block wrapped in a figure is dropped too), lines with no closing punctuation whose words are half or more inside `<a href>` (a third for an `li`; headings are kept), and any line that is only a share, follow or newsletter prompt, or have no letters at all (such as `79%`), and social network names, video embed titles and durations, ad labels, image credits and "photo courtesy" captions, "N min read", copyright lines, rows of share buttons and comment login prompts (`_JUNK`). It does not use trafilatura for this, because trafilatura drops headings and returns nothing for a very short body. It skips paywalled bookmarks and categories other than article, email, text and Markdown. A 429 response stops the Instapaper part of the run without a retry. If listing the bookmarks fails for any reason other than a 401, the run skips Instapaper and still processes the URLs. A 401 exits. Archiving happens only after the episode is in `episodes.json`, so a failed bookmark stays tagged and the next run retries it. After the archive call, `instapaper.retag` removes `TAG` (by tag id, taken from the bookmark's `tags` list, matching the name without regard to case) and adds `TAG-archived` (by name, which Instapaper creates if it does not exist) in one `POST /bookmarks/{id}/tags`. The retag comes after the archive, so a failed archive leaves the bookmark under `TAG` for the next run. A failed retag is not retried, because the next run skips archived bookmarks. A bookmark whose URL is already in `episodes.json` is archived without a new episode. The tag listing also returns archived bookmarks, so the script skips any bookmark with `archived` set. A private bookmark, such as an email or a note, can have no URL. The script then keys its episode as `instapaper:<id>`, and the feed item has no `<link>`.
- **Publishing:** `publish.sh [OUT]` reads `PODCAST_DEST` from `~/.config/articles2pod/publish.env` and makes two `rsync` calls: the `*.mp3` files first, then `feed.xml`. Any other file in `OUT` stays local. `make run` reads `PODCAST_BASE_URL` from the same file, and checks that it and `PODCAST_DEST` are set before it converts any bookmark. `--mkpath` needs rsync 3.2.3 or later at both ends. It does not upload `episodes.json`, and it stops at the first failure. `articles2pod.py` itself never uploads.
- **Image credits:** both paths pass the extracted text through `drop_credits`, which removes lines of up to 120 characters starting with "Featured Image:", "Image/Photo/Picture credit(s):" or "Photo:". It runs before the empty-text check and before `--review` writes its file, so a text of only credits makes no episode, and the review file holds the text that is read.
- **Review:** `--review` writes each new article's title, author and text to `OUT/review/<episode id>.txt` (line 1 title, line 2 author, a blank line, then the text) and stops: no Kokoro pool, no synthesis, no archive, no feed. It never overwrites an existing review file. A normal run uses an article's review file, if there is one, instead of fetching or parsing it, and deletes the file once the episode is in `episodes.json`. A review file with no text left makes no episode, so the bookmark stays tagged.
- **State:** `episodes.json` in the `--out` directory lists finished episodes. A re-run skips URLs already in it and rebuilds `feed.xml` from it. The episode ID and the MP3 filename are the first 12 hex characters of the URL's SHA-1 hash.
- **Parallel synthesis:** synthesis takes almost all the run time. Kokoro on CPU speeds up little past 2 threads, so `main` starts a `spawn` pool of `WORKERS` processes with `THREADS_PER_WORKER` threads each. Each worker loads its own `KPipeline` in `init_worker`. `synthesise` sends one paragraph per job with `pool.imap`, which returns results in input order. Use `spawn` rather than `fork`, because forking after torch has started its thread pool can deadlock.
- **Voice and language:** the first letter of the voice name sets Kokoro's `lang_code`. For example, `bf_emma` uses `b` (British English) and `af_heart` uses `a` (American English). `--voice` also takes a weighted blend such as `bf_emma:0.4,af_heart:0.6`. Each worker averages the voice tensors in `load_voice`, and the first voice sets `lang_code`.
- **Pauses:** `synthesise` adds 0.25 s between the pieces Kokoro splits a paragraph into. After each paragraph, `pause_after` adds 1.2 s after the intro, 1.0 s after a short line with no closing punctuation (probably a heading) and 0.7 s otherwise, each varied by ±15%. The random generator is seeded from the text length, so a re-run gives the same audio.

## Dependencies

- `pyproject.toml` installs torch from the PyTorch CPU-only index. The default wheel pulls several GB of CUDA libraries that this project does not use.
- `en-core-web-sm` is pinned by URL, so misaki does not download it at the first run.
- After you change a dependency, run `uv lock`, and commit `pyproject.toml` and `uv.lock` together.
- Dependabot opens weekly update PRs for uv and GitHub Actions. `dependabot-auto-merge.yml` turns on auto-merge for each of them, including major updates. This needs two repository settings: "Allow auto-merge", and `test` as a required status check on `main`. With both set, GitHub merges a PR only after `test` passes. Without "Allow auto-merge", the auto-merge job fails and the PR stays open. Without the required check, `gh pr merge --auto` merges the PR at once, before `test` finishes.
