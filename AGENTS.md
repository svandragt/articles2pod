# AGENTS.md

This file provides guidance to coding agents when working with code in this repository.

## What this is

`articles2pod.py` is a single-file proof of concept. It fetches web articles, reads them aloud with the Kokoro text-to-speech model, writes one MP3 per article and builds a podcast RSS feed.

## Commands

```sh
uv sync                                    # install dependencies from uv.lock
uv run articles2pod.py URL [URL ...] --out ./podcast --base-url https://example.com/podcast
```

The only system requirement is `ffmpeg`. The `espeakng-loader` package bundles espeak-ng. The project has no tests and no linter configuration.

## How it works

The pipeline runs in this order: `fetch_article` (trafilatura extracts the title, author and text), then `synthesise` (Kokoro), then `write_mp3` (ffmpeg, 64 kbit/s mono), then `write_feed` (RSS with iTunes tags).

- **State:** `episodes.json` in the `--out` directory lists finished episodes. A re-run skips URLs already in it and rebuilds `feed.xml` from it. The episode ID and the MP3 filename are the first 12 hex characters of the URL's SHA-1 hash.
- **Parallel synthesis:** synthesis takes almost all the run time. Kokoro on CPU speeds up little past 2 threads, so `main` starts a `spawn` pool of `WORKERS` processes with `THREADS_PER_WORKER` threads each. Each worker loads its own `KPipeline` in `init_worker`. `synthesise` sends one paragraph per job with `pool.imap`, which returns results in input order. Use `spawn` rather than `fork`, because forking after torch has started its thread pool can deadlock.
- **Voice and language:** the first letter of the voice name sets Kokoro's `lang_code`. For example, `bf_emma` uses `b` (British English) and `af_heart` uses `a` (American English).

## Dependencies

- `pyproject.toml` installs torch from the PyTorch CPU-only index. The default wheel pulls several GB of CUDA libraries that this project does not use.
- `en-core-web-sm` is pinned by URL, so misaki does not download it at the first run.
- After you change a dependency, run `uv lock`, and commit `pyproject.toml` and `uv.lock` together.
