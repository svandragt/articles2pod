# articles2pod

Listen to your reading list. articles2pod turns web articles into MP3s read aloud by the [Kokoro](https://huggingface.co/hexgrad/Kokoro-82M) text-to-speech model, and builds a podcast feed that any podcast app can subscribe to. It can read articles from URLs that you give it, or from bookmarks that you tag in Instapaper.

## Requirements

- [uv](https://docs.astral.sh/uv/)
- `ffmpeg`
- A web server that serves one directory, so that your podcast app can download the feed and the MP3s

The voice model runs on your CPU. An article of about 4,500 words takes around 3 minutes on a 12-core laptop.

## Install

The repository is private, so you need access to it before you can clone it.

```sh
git clone https://github.com/svandragt/articles2pod.git
cd articles2pod
uv sync
```

The first run downloads the voice model, about 300 MB.

## Turn articles into episodes

Give the script one or more article URLs, the directory to write to, and the public URL of that directory:

```sh
uv run articles2pod.py https://example.com/some-article \
  --out ./podcast --base-url https://my-server.example/podcast
```

The script writes one MP3 per article and a `feed.xml` to `./podcast`. Copy or serve that directory at the `--base-url` address, then subscribe to `https://my-server.example/podcast/feed.xml` in your podcast app.

You can run the same command again with more URLs. The script skips URLs that it has already made into episodes, and adds the new ones to the feed. It compares URLs exactly, so the same article at a URL with extra tracking parameters becomes a second episode.

To choose a different voice or feed title, use `--voice` and `--title`:

```sh
uv run articles2pod.py https://example.com/some-article \
  --out ./podcast --base-url https://my-server.example/podcast \
  --voice bm_george --title "My listening list"
```

Only voices whose names start with `b` (British English) or `a` (American English) work. The default voice is `bf_emma:0.4,af_heart:0.6`, a blend with a British accent.

You can also blend voices by weight, for example `--voice bf_emma:0.4,af_heart:0.6`. The first voice in the list sets the accent. To change the speaking rate, use `--speed`, for example `--speed 0.95`.

## Read articles from Instapaper

To turn Instapaper bookmarks into episodes, tag them in Instapaper and pass the tag to the script.

1. Create an application at [instapaper.com/developers/applications](https://www.instapaper.com/developers/applications). Name it after your own copy, for example `articles2pod`. If the form asks for a callback URL, enter `http://localhost/callback`. The script doesn't use it.
2. Select the application and click **Generate access token**. Instapaper shows the token once, so save it in a file that only you can read:

   ```sh
   mkdir -p ~/.config/articles2pod
   install -m 600 /dev/stdin ~/.config/articles2pod/token   # paste the token, press Enter, then press Ctrl-D
   ```

3. In Instapaper, tag the articles you want to hear, for example with `listen`.
4. Run the script with the tag and the token:

   ```sh
   INSTAPAPER_TOKEN=$(cat ~/.config/articles2pod/token) uv run articles2pod.py \
     --instapaper listen --out ./podcast --base-url https://my-server.example/podcast
   ```

The script reads each tagged bookmark as Instapaper saved it, so it also works for emailed newsletters and pages that need a login. After it makes an episode, it **archives the bookmark** in Instapaper and replaces its tag with the same tag plus `-archived`, for example `listen-archived`. A bookmark that already has an episode, for example because you gave its URL earlier, is archived without a new episode.

If the script fails on a bookmark, the bookmark stays tagged and the next run tries it again. If only the tag change fails, the bookmark is archived but keeps its old tag, and the script does not try the tag change again. If Instapaper limits the number of requests (HTTP 429), the script stops reading bookmarks, and the rest wait for the next run.

The script skips some bookmarks and leaves them tagged:

- bookmarks that Instapaper marks as paywalled, because Instapaper may hold only a preview of the article
- bookmarks that are not articles, emails, plain text or Markdown, such as videos or PDFs

The script checks skipped bookmarks again on every run. To stop that, remove the tag from them.

You can combine article URLs and `--instapaper` in one run.

## Publish to your own server

Podcast apps such as Overcast fetch the feed from their own servers, so the feed must be on a public HTTPS address. You need SSH access to the server, and rsync 3.2.3 or later on both your computer and the server.

1. Create a random path:

   ```sh
   openssl rand -hex 16
   ```

2. Save the destination and the public URL in `~/.config/articles2pod/publish.env`, with mode 600. Use the random path in both:

   ```sh
   mkdir -p ~/.config/articles2pod
   install -m 600 /dev/stdin ~/.config/articles2pod/publish.env <<'EOF'
   PODCAST_DEST=my-server:/var/www/example.com/html/podcast/<random>/
   PODCAST_BASE_URL=https://example.com/podcast/<random>
   EOF
   ```

3. Run `make run`. It makes episodes from the bookmarks tagged `listen` (use `make run TAG=other` for another tag), then uploads the directory. To upload without making episodes, run `make publish`.

   To check the text before it's read aloud, run `make review` first (with the same `TAG` as `make run`, such as `make review TAG=other`). It writes each new article to `podcast/review/<id>.txt` (line 1 the title, line 2 the author, then a blank line and the text). Delete any lines you don't want to hear, then run `make run`, which reads your edited files.
4. In your podcast app, subscribe to the `PODCAST_BASE_URL` from step 2 followed by `/feed.xml`, for example `https://example.com/podcast/<random>/feed.xml`.

The path is what keeps the feed private, because it contains other people's articles. Don't share it, and don't submit the feed to a podcast directory.

The upload sends only the MP3s, then `feed.xml`. Other files in the directory, such as `episodes.json`, stay on your machine. If an upload fails, run `make publish` to try again.

## Run the tests

```sh
make test
```

This runs `uv run pytest`. The tests don't need a network connection or the voice model.
