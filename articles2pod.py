#!/usr/bin/env python3
"""Proof of concept: turn read-it-later articles into MP3s plus a podcast feed.

Usage:
  uv run articles2pod.py URL [URL ...] --out ./podcast --base-url https://puffin.example/podcast
  INSTAPAPER_TOKEN=... uv run articles2pod.py --instapaper listen --out ./podcast --base-url ...

--instapaper TAG reads every Instapaper bookmark tagged TAG, in addition to any URLs, and archives
each bookmark it turns into an episode, replacing its tag TAG with TAG-archived. Create the token at
https://www.instapaper.com/developers/applications ("Generate access token") and pass it in the
INSTAPAPER_TOKEN environment variable.

System requirement: ffmpeg. (espeak-ng comes bundled via the espeakng-loader package.)
Re-running is safe: URLs already in episodes.json are skipped.

--review writes each new article's text to OUT/review/<id>.txt and stops, without synthesis or
archiving. Edit those files (line 1 the title, line 2 the author, then a blank line and the text),
then run again without --review: an episode uses its review file instead of a fresh extraction.
"""
import argparse
import hashlib
import json
import multiprocessing
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np
import soundfile as sf
import torch
import trafilatura
from kokoro import KPipeline

import instapaper

SAMPLE_RATE = 24000
ITUNES = "http://www.itunes.com/dtds/podcast-1.0.dtd"
# Kokoro on CPU barely speeds up past 2 threads, so run one 2-thread worker per 2 physical cores.
THREADS_PER_WORKER = 2
WORKERS = max(1, (os.cpu_count() or 2) // 2 // THREADS_PER_WORKER)

# Instapaper bookmark categories that read well aloud: article, email, text, Markdown
SPEAKABLE_CATEGORIES = {0, 1, 5, 6}

_pipeline = None  # one per worker process
_speed = 1.0
_voices = {}  # voice spec -> style tensor, per worker


def image_credit(line):
    # a credit is a short line; a long paragraph that starts "Photo:" is article text
    return len(line) <= 120 and bool(re.match(r"\(?(featured image|(image|photo|picture) credits?|photo):", line, re.I))


def drop_credits(text):
    return "\n".join(line for line in text.split("\n") if not image_credit(line)).strip()


def fetch_article(url):
    html = trafilatura.fetch_url(url)
    if not html:
        raise RuntimeError(f"could not fetch {url}")
    text = drop_credits(trafilatura.extract(html, include_comments=False, include_tables=False) or "")
    if not text:
        raise RuntimeError(f"no readable text in {url}")
    meta = trafilatura.extract_metadata(html)
    title = meta.title if meta and meta.title else url
    author = meta.author if meta and meta.author else None
    return title, author, text


def episode_id(url):
    return hashlib.sha1(url.encode()).hexdigest()[:12]


def review_path(out, url):
    return out / "review" / f"{episode_id(url)}.txt"


def write_review(path, title, author, text):
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"{title}\n{author or ''}\n\n{text}\n")


def read_review(path):
    """(title, author, text) from a review file, or None if there is none."""
    if not path.exists():
        return None
    title, _, rest = path.read_text().partition("\n")
    author, _, text = rest.partition("\n")
    return title.strip(), author.strip() or None, text.strip()


def to_numpy(audio):
    return audio.cpu().numpy() if hasattr(audio, "cpu") else np.asarray(audio)


def parse_voice(spec):
    """'af_heart' or a weighted blend 'af_heart:0.7,bf_emma:0.3' -> [(name, weight)], weights sum to 1."""
    parts = []
    for item in spec.split(","):
        name, _, weight = item.strip().partition(":")
        parts.append((name, float(weight) if weight else 1.0))
    total = sum(w for _, w in parts)
    if not parts[0][0] or total <= 0:
        raise ValueError(f"bad voice: {spec!r}")
    return [(name, w / total) for name, w in parts]


def init_worker(lang_code, speed=1.0):
    global _pipeline, _speed, _voices
    torch.set_num_threads(THREADS_PER_WORKER)
    _pipeline = KPipeline(lang_code=lang_code, repo_id="hexgrad/Kokoro-82M")
    _speed, _voices = speed, {}


def load_voice(spec):
    # a blend is a weighted average of the voice style tensors
    if spec not in _voices:
        _voices[spec] = sum(w * _pipeline.load_single_voice(name) for name, w in parse_voice(spec))
    return _voices[spec]


def speak(job):
    voice, paragraph = job
    return [to_numpy(audio).astype(np.float32)
            for _, _, audio in _pipeline(paragraph, voice=load_voice(voice), speed=_speed)]


def pause_after(paragraph, is_intro, rng):
    """Seconds of silence after a paragraph: longer after the intro and headings, a little uneven."""
    if is_intro:
        seconds = 1.2
    elif len(paragraph) < 80 and not paragraph.rstrip().endswith((".", "!", "?", ":", ";", ",")):
        seconds = 1.0  # short line without closing punctuation: probably a heading
    else:
        seconds = 0.7
    return seconds * rng.uniform(0.85, 1.15)


def silence(seconds):
    return np.zeros(int(SAMPLE_RATE * seconds), dtype=np.float32)


def synthesise(pool, voice, title, author, text):
    intro = title + (f", by {author}." if author else ".")
    paragraphs = [intro] + [p for p in text.split("\n") if p.strip()]
    rng = np.random.default_rng(len(text))  # same article, same pauses
    chunks = []
    # imap returns results in input order, so paragraphs stay in sequence
    for i, pieces in enumerate(pool.imap(speak, [(voice, p) for p in paragraphs])):
        for j, audio in enumerate(pieces):
            chunks.append(audio)
            # Kokoro splits long paragraphs; keep those joins short so the paragraph still flows
            if j < len(pieces) - 1:
                chunks.append(silence(0.25))
        chunks.append(silence(pause_after(paragraphs[i], i == 0, rng)))
    return np.concatenate(chunks)


def write_mp3(audio, path, title):
    # encode to .tmp and rename, so an interrupted run never leaves a partial MP3 that gets published
    tmp = path.with_suffix(".mp3.tmp")
    with tempfile.NamedTemporaryFile(suffix=".wav") as wav:
        sf.write(wav.name, audio, SAMPLE_RATE)
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", wav.name,
             "-codec:a", "libmp3lame", "-b:a", "64k", "-ac", "1",
             "-metadata", f"title={title}", "-f", "mp3", str(tmp)],
            check=True,
        )
    os.replace(tmp, path)


def add_episode(pool, args, db_path, episodes, url, title, author, text):
    audio = synthesise(pool, args.voice, title, author, text)
    ep_id = episode_id(url)
    mp3 = args.out / f"{ep_id}.mp3"
    write_mp3(audio, mp3, title)
    episodes.append({
        "id": ep_id, "url": url, "title": title, "file": mp3.name,
        "bytes": mp3.stat().st_size, "seconds": round(len(audio) / SAMPLE_RATE),
        "published": datetime.now(timezone.utc).isoformat(),
    })
    # write then rename, so a crash mid-write cannot leave a truncated episodes.json
    tmp = db_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(episodes, indent=2))
    os.replace(tmp, db_path)
    review_path(args.out, url).unlink(missing_ok=True)


def write_feed(out, base_url, episodes, feed_title):
    ET.register_namespace("itunes", ITUNES)
    rss = ET.Element("rss", version="2.0")
    ch = ET.SubElement(rss, "channel")
    ET.SubElement(ch, "title").text = feed_title
    ET.SubElement(ch, "link").text = base_url
    ET.SubElement(ch, "description").text = "Read-it-later articles, read aloud."
    for ep in sorted(episodes, key=lambda e: e["published"], reverse=True):
        item = ET.SubElement(ch, "item")
        ET.SubElement(item, "title").text = ep["title"]
        if ep["url"].startswith("http"):
            ET.SubElement(item, "link").text = ep["url"]
        ET.SubElement(item, "guid", isPermaLink="false").text = ep["id"]
        published = datetime.fromisoformat(ep["published"])
        ET.SubElement(item, "pubDate").text = format_datetime(published)
        ET.SubElement(item, "enclosure", url=f"{base_url}/{ep['file']}",
                      length=str(ep["bytes"]), type="audio/mpeg")
        ET.SubElement(item, f"{{{ITUNES}}}duration").text = str(ep["seconds"])
    ET.indent(rss)
    ET.ElementTree(rss).write(out / "feed.xml", encoding="utf-8", xml_declaration=True)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("urls", nargs="*")
    p.add_argument("--instapaper", metavar="TAG", help="also read the Instapaper bookmarks tagged TAG, "
                   "then archive them and retag them TAG-archived (needs INSTAPAPER_TOKEN)")
    p.add_argument("--out", type=Path, default=Path("podcast"))
    p.add_argument("--base-url", required=True, help="public URL of the --out directory")
    p.add_argument("--voice", default="bf_emma:0.4,af_heart:0.6", help="Kokoro voice, e.g. bf_emma or af_heart, "
                   "or a weighted blend such as af_heart:0.7,bf_emma:0.3")
    p.add_argument("--speed", type=float, default=1.0, help="speaking rate, e.g. 0.95 or 1.05")
    p.add_argument("--title", default="My reading list")
    p.add_argument("--review", action="store_true", help="write each new article's text to "
                   "OUT/review/ for editing, then stop; the next run without --review uses it")
    args = p.parse_args()
    if not args.urls and not args.instapaper:
        p.error("give at least one URL or --instapaper TAG")
    token = os.environ.get("INSTAPAPER_TOKEN")
    try:
        parse_voice(args.voice)
    except ValueError:
        p.error(f"bad --voice: {args.voice}")
    if args.instapaper and not token:
        p.error("--instapaper needs the INSTAPAPER_TOKEN environment variable")

    args.out.mkdir(parents=True, exist_ok=True)
    base_url = args.base_url.rstrip("/")
    db_path = args.out / "episodes.json"
    episodes = json.loads(db_path.read_text()) if db_path.exists() else []
    known = {ep["url"] for ep in episodes}

    bookmarks = []
    if args.instapaper:
        try:
            # the tag section also lists archived bookmarks, which are already done
            bookmarks = [b for b in instapaper.tagged(token, args.instapaper) if not b.get("archived")]
        except instapaper.InstapaperError as e:
            if e.status == 401:
                sys.exit("Instapaper token missing, unknown or revoked: check INSTAPAPER_TOKEN")
            print(f"{e}; skipping Instapaper bookmarks this run", file=sys.stderr)
        except OSError as e:  # network errors and timeouts
            print(f"Instapaper unreachable: {e}; skipping Instapaper bookmarks this run",
                  file=sys.stderr)

    # lang_code follows the (first) voice's prefix: 'b' = British English, 'a' = American
    # spawn, not fork: forking a process that has loaded torch can deadlock its thread pools
    pool = None if args.review else multiprocessing.get_context("spawn").Pool(
        WORKERS, initializer=init_worker, initargs=(args.voice[0], args.speed))

    def stage(url, title, author, text):
        """In --review mode write the review file and return True: the caller stops there."""
        if not args.review:
            return False
        path = review_path(args.out, url)
        if not path.exists():  # never overwrite a file someone may have edited
            write_review(path, title, author, text)
        print(f"review: {path}")
        return True

    for url in args.urls:
        if url in known:
            print(f"skip (done): {url}")
            continue
        try:
            title, author, text = read_review(review_path(args.out, url)) or fetch_article(url)
            if stage(url, title, author, text):
                continue
            if not text:
                raise RuntimeError(f"review file has no text: {review_path(args.out, url)}")
            print(f"reading: {title}")
            add_episode(pool, args, db_path, episodes, url, title, author, text)
        except Exception as e:
            print(f"failed: {url}: {e}", file=sys.stderr)
            continue
        known.add(url)

    for bookmark in bookmarks:
        # private bookmarks (emails, notes) may have no URL; key them by ID instead
        url = bookmark.get("url") or f"instapaper:{bookmark['id']}"
        try:
            if url in known:
                print(f"skip (done): {url}")
            elif bookmark["category"] not in SPEAKABLE_CATEGORIES:
                print(f"skip (category {bookmark['category']}): {url}")
                continue
            else:
                reviewed = read_review(review_path(args.out, url))
                if reviewed:
                    title, author, text = reviewed
                else:
                    title, author, html, paywalled = instapaper.parse(token, bookmark["id"])
                    if paywalled:
                        print(f"skip (paywalled): {url}")
                        continue
                    text = drop_credits(instapaper.text(html))
                    title = title or bookmark.get("title") or url
                if not text:
                    raise RuntimeError(f"no readable text in {url}")
                if stage(url, title, author, text):
                    continue
                print(f"reading: {title}")
                add_episode(pool, args, db_path, episodes, url, title, author, text)
                known.add(url)
            if args.review:
                continue
            # archive only once the episode is in episodes.json, so a failure is retried next run
            instapaper.archive(token, bookmark["id"])
            print(f"archived: {url}")
            instapaper.retag(token, bookmark, args.instapaper, f"{args.instapaper}-archived")
        except instapaper.InstapaperError as e:
            print(f"failed: {url}: {e}", file=sys.stderr)
            if e.status == 429:
                break
        except Exception as e:
            print(f"failed: {url}: {e}", file=sys.stderr)

    if args.review:
        return
    pool.close()
    write_feed(args.out, base_url, episodes, args.title)
    print(f"feed: {base_url}/feed.xml")


if __name__ == "__main__":
    main()
