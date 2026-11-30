import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import numpy as np
import pytest

import articles2pod
import instapaper

PARAGRAPHS = [
    "The first paragraph talks about puffins and how they live on remote cliffs along the northern coasts, nesting in burrows.",
    "The second paragraph explains what they eat: sand eels, mostly, caught in dives that can last for over a minute at a time.",
    "The third paragraph closes the article with a note about conservation efforts and the numbers recorded across the last decade.",
]
BODY = "<html><body><div>" + "".join(f"<p>{p}</p>" for p in PARAGRAPHS) + "</div></body></html>"


class FakeAPI:
    """Serves canned JSON under /api/2 and records every request."""

    def __init__(self):
        self.requests = []
        self.routes = {}  # (method, path) -> (status, body) or a function(request) -> (status, body)

    def bookmarks(self, *bookmarks):
        self.routes[("GET", "/bookmarks")] = (200, {"bookmarks": list(bookmarks), "total": len(bookmarks)})

    def parse(self, bookmark_id, title="Parsed title", author=None, body=BODY, paywalled=False):
        self.routes[("GET", f"/bookmarks/{bookmark_id}/parse")] = (200, {
            "metadata": {"title": title, "author": author},
            "content": {"body": body, "paywalled": paywalled},
        })

    def archive(self, bookmark_id, on_request=None):
        self.routes[("POST", f"/bookmarks/{bookmark_id}/move")] = on_request or (200, {})
        self.routes[("POST", f"/bookmarks/{bookmark_id}/tags")] = (200, {"created_tags": [], "tags": []})

    def archived(self):
        return [r.path for r in self.requests if r.method == "POST" and r.path.endswith("/move")]

    def retagged(self):
        return [(r.path, json.loads(r.body)) for r in self.requests if r.path.endswith("/tags")]


@pytest.fixture
def api(monkeypatch):
    fake = FakeAPI()

    class Handler(BaseHTTPRequestHandler):
        def serve(self):
            url = urlsplit(self.path)
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            path = url.path.removeprefix("/api/2") if url.path.startswith("/api/2/") else None
            request = SimpleNamespace(method=self.command, path=path, query=parse_qs(url.query),
                                      headers=self.headers, body=body)
            fake.requests.append(request)
            route = fake.routes.get((request.method, path), (404, {"error": {"code": 0, "message": "no such route"}}))
            status, payload = route(request) if callable(route) else route
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = serve

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(instapaper, "API", f"http://127.0.0.1:{server.server_port}/api/2")
    yield fake
    server.shutdown()
    server.server_close()


def test_tagged_sends_bearer_and_tag_and_pages_to_total(api):
    def page(request):
        offset = int(request.query["offset"][0])
        return 200, {"bookmarks": [{"id": i} for i in range(offset, min(offset + 2, 3))], "total": 3}

    api.routes[("GET", "/bookmarks")] = page
    assert instapaper.tagged("tok", "listen") == [{"id": 0}, {"id": 1}, {"id": 2}]
    first, second = api.requests
    assert first.headers["Authorization"] == "Bearer tok"
    assert first.headers["Accept"] == "application/json"
    assert first.headers["User-Agent"] == "articles2pod"
    assert first.query == {"section": ["tag"], "tag": ["listen"], "limit": ["500"], "offset": ["0"]}
    assert second.query["offset"] == ["2"]


def test_tagged_stops_on_empty_page(api):
    api.routes[("GET", "/bookmarks")] = (200, {"bookmarks": [], "total": 5})
    assert instapaper.tagged("tok", "listen") == []
    assert len(api.requests) == 1


def test_parse_returns_title_author_html_paywalled(api):
    api.parse(7, title="A title", author={"name": "Ann", "url": "https://example.com/ann"})
    assert instapaper.parse("tok", 7) == ("A title", "Ann", BODY, False)
    assert api.requests[0].headers["Authorization"] == "Bearer tok"


@pytest.mark.parametrize("author", [None, {"url": "https://example.com"}])
def test_parse_author_none_when_missing(api, author):
    api.parse(7, author=author, paywalled=True)
    title, author, html, paywalled = instapaper.parse("tok", 7)
    assert (author, paywalled) == (None, True)


def test_text_gives_one_line_per_paragraph():
    assert instapaper.text(BODY).split("\n") == PARAGRAPHS


def test_text_keeps_headings_as_their_own_line():
    assert instapaper.text("<h1>Title</h1><p>Body.</p><h2>Next</h2><p>More.</p>") == "Title\nBody.\nNext\nMore."


def test_text_keeps_a_short_body():
    assert instapaper.text("<p>Tiny body.</p>") == "Tiny body."


def test_text_splits_sections_and_definition_lists():
    html = ("<p>head</p><section>S</section><article>A</article><dl><dt>T</dt><dd>D</dd></dl>x<hr>y")
    assert instapaper.text(html) == "head\nS\nA\nT\nD\nx\ny"


def test_text_keeps_a_line_break_where_a_figure_or_table_was():
    assert instapaper.text("Start<figure>x</figure>end<table><tr><td>y</td></tr></table>more") == \
        "Start\nend\nmore"


def test_text_drops_figures_and_their_contents():
    # an infographic built from divs, as in a saved Search Engine Journal article
    html = ("<p>Before.</p><figure><img src='x'><div><div>PROCESS</div><div>TYPICAL</div></div>"
            "<div>Discovery (new URL)</div><div>~20 hours</div><figcaption>Cap</figcaption>"
            "</figure><p>After.</p>")
    assert instapaper.text(html) == "Before.\nAfter."


def test_text_drops_tables_and_lines_without_letters():
    html = ("<p>Before.</p><table><caption>C</caption><tr><th>Region</th><td>25%</td></tr></table>"
            "<div>79%</div><div>1,410</div><div>≈4.4 mo</div><p>After.</p>")
    assert instapaper.text(html) == "Before.\n≈4.4 mo\nAfter."


def test_text_inline_tags_do_not_split_a_line():
    html = '<p>A <a href="https://example.com">link</a>, <em>emphasis</em> and <code>code</code>.</p>'
    assert instapaper.text(html) == "A link, emphasis and code."


def test_text_unescapes_entities_and_collapses_whitespace():
    assert instapaper.text("<p>Fish &amp;\n   chips   &lt;3</p>") == "Fish & chips <3"


def test_text_drops_script_style_and_empty_blocks():
    html = "<style>p {color: red}</style><p></p><p>Kept.</p><script>var x = 1;</script><div> </div>"
    assert instapaper.text(html) == "Kept."


def test_text_ignores_a_stray_closing_tag():
    assert instapaper.text("<p>One</p></style><p>Two</p></script><p>Three</p>") == "One\nTwo\nThree"


def test_text_of_empty_html_is_empty():
    assert instapaper.text("<html><body></body></html>") == ""


def test_archive_posts_move_to_archive(api):
    api.archive(7, on_request=(200, {}))
    instapaper.archive("tok", 7)
    request = api.requests[0]
    assert request.headers["Authorization"] == "Bearer tok"
    assert request.headers["Content-Type"] == "application/json"
    assert json.loads(request.body) == {"section": "archive"}


def test_retag_removes_old_tag_by_id_and_adds_new_by_name(api):
    api.archive(7)
    tags = [{"id": 3, "name": "listen", "slug": "listen", "count": 1},
            {"id": 4, "name": "keep", "slug": "keep", "count": 1}]
    instapaper.retag("tok", {"id": 7, "tags": tags}, "listen", "listen-archived")
    assert api.retagged() == [("/bookmarks/7/tags", {"remove_tags": [{"id": 3}],
                                                     "add_tags": [{"name": "listen-archived"}]})]


def test_retag_without_old_tag_on_bookmark_only_adds(api):
    api.archive(7)
    instapaper.retag("tok", {"id": 7}, "listen", "listen-archived")
    assert api.retagged()[0][1] == {"remove_tags": [], "add_tags": [{"name": "listen-archived"}]}


def test_retag_matches_the_old_tag_ignoring_case(api):
    api.archive(7)
    instapaper.retag("tok", {"id": 7, "tags": [{"id": 3, "name": "listen"}]}, "Listen", "Listen-archived")
    assert api.retagged()[0][1]["remove_tags"] == [{"id": 3}]


def test_error_carries_status_and_message(api):
    api.routes[("GET", "/bookmarks")] = (429, {"error": {"code": 0, "message": "slow down"}})
    with pytest.raises(instapaper.InstapaperError, match="slow down") as err:
        instapaper.tagged("tok", "listen")
    assert err.value.status == 429


def test_error_without_message_uses_reason(api):
    api.routes[("GET", "/bookmarks")] = (401, "not an object")
    with pytest.raises(instapaper.InstapaperError) as err:
        instapaper.tagged("tok", "listen")
    assert err.value.status == 401
    assert "Unauthorized" in str(err.value)


# main()'s Instapaper path, with synthesis and the worker pool stubbed.


@pytest.fixture
def app(api, monkeypatch, tmp_path):
    out = tmp_path / "podcast"
    run = SimpleNamespace(out=out, pools=0, synthesised=[], fail_synthesis=False, fetched=[])

    def synthesise(pool, voice, title, author, text):
        if run.fail_synthesis:
            raise RuntimeError("synthesis broke")
        run.synthesised.append((title, author, text))
        return np.zeros(2400, dtype=np.float32)

    def write_mp3(audio, path, title):
        path.write_bytes(b"mp3")

    def fetch_article(url):
        run.fetched.append(url)
        return "Fetched title", None, PARAGRAPHS[0]

    def get_context(method):
        def pool(*args, **kwargs):
            run.pools += 1
            return SimpleNamespace(close=lambda: None)
        return SimpleNamespace(Pool=pool)

    monkeypatch.setattr(articles2pod, "synthesise", synthesise)
    monkeypatch.setattr(articles2pod, "write_mp3", write_mp3)
    monkeypatch.setattr(articles2pod, "fetch_article", fetch_article)
    monkeypatch.setattr(articles2pod, "multiprocessing", SimpleNamespace(get_context=get_context))
    monkeypatch.setenv("INSTAPAPER_TOKEN", "tok")

    def main(*args):
        argv = ["articles2pod.py", "--out", str(out), "--base-url", "https://example.com/pod", *args]
        monkeypatch.setattr(sys, "argv", argv)
        articles2pod.main()

    run.main = main
    run.episodes = lambda: json.loads((out / "episodes.json").read_text())
    return run


def bookmark(bookmark_id, category=0, url=None, archived=False):
    return {"id": bookmark_id, "url": url or f"https://example.com/{bookmark_id}",
            "title": f"Bookmark {bookmark_id}", "author": "", "category": category,
            "archived": archived, "tags": [{"id": 3, "name": "listen", "slug": "listen", "count": 1}]}


def test_archived_bookmark_is_left_alone(app, api):
    # section=tag also lists archived bookmarks; without this, every run re-archives them
    api.bookmarks(bookmark(7, archived=True))
    app.main("--instapaper", "listen")
    assert app.synthesised == []
    assert [r.path for r in api.requests] == ["/bookmarks"]


def test_successful_bookmark_is_archived_after_episodes_json_is_written(app, api):
    seen = []
    api.bookmarks(bookmark(7))
    api.parse(7, title="Parsed title", author={"name": "Ann"})
    api.archive(7, on_request=lambda request: (seen.append(app.episodes()), (200, {}))[1])
    app.main("--instapaper", "listen")
    assert [ep["url"] for ep in seen[0]] == ["https://example.com/7"]
    assert app.synthesised == [("Parsed title", "Ann", "\n".join(PARAGRAPHS))]
    assert api.archived() == ["/bookmarks/7/move"]
    assert (app.out / "feed.xml").exists()


def test_archived_bookmark_has_tag_replaced_with_tag_archived(app, api):
    api.bookmarks(bookmark(7))
    api.parse(7)
    api.archive(7)
    app.main("--instapaper", "listen")
    assert api.retagged() == [("/bookmarks/7/tags", {"remove_tags": [{"id": 3}],
                                                     "add_tags": [{"name": "listen-archived"}]})]
    # retag after the move: a failed move must leave the bookmark under its tag for the next run
    assert [r.path for r in api.requests if r.method == "POST"] == ["/bookmarks/7/move", "/bookmarks/7/tags"]


def test_failed_move_sends_no_retag(app, api):
    api.bookmarks(bookmark(7))
    api.parse(7)
    api.archive(7)
    api.routes[("POST", "/bookmarks/7/move")] = (500, {"error": {"code": 0, "message": "boom"}})
    app.main("--instapaper", "listen")
    assert api.retagged() == []


def test_short_bookmark_body_is_made_into_an_episode_and_archived(app, api):
    api.bookmarks(bookmark(7))
    api.parse(7, body="<p>Tiny body.</p>")
    api.archive(7)
    app.main("--instapaper", "listen")
    assert [t for _, _, t in app.synthesised] == ["Tiny body."]
    assert api.archived() == ["/bookmarks/7/move"]


def test_bookmark_without_parsed_title_uses_bookmark_title(app, api):
    api.bookmarks(bookmark(7))
    api.parse(7, title=None)
    app.main("--instapaper", "listen")
    assert app.synthesised[0][0] == "Bookmark 7"


def test_bookmarks_without_url_get_their_own_episodes(app, api):
    no_url, empty_url = bookmark(7, category=1), bookmark(8, category=5)
    del no_url["url"]
    empty_url["url"] = ""
    api.bookmarks(no_url, empty_url)
    for i in (7, 8):
        api.parse(i)
        api.archive(i)
    app.main("--instapaper", "listen")
    assert [ep["url"] for ep in app.episodes()] == ["instapaper:7", "instapaper:8"]
    assert api.archived() == ["/bookmarks/7/move", "/bookmarks/8/move"]
    assert "<link>instapaper:" not in (app.out / "feed.xml").read_text()


def test_failing_synthesis_leaves_bookmark_unarchived(app, api):
    app.fail_synthesis = True
    api.bookmarks(bookmark(7))
    api.parse(7)
    api.archive(7)
    app.main("--instapaper", "listen")
    assert api.archived() == []
    assert not (app.out / "episodes.json").exists()


def test_text_of_only_image_credits_leaves_bookmark_unarchived(app, api):
    api.bookmarks(bookmark(7))
    api.parse(7, body="<p>Featured Image: Master1305/Shutterstock.</p>")
    api.archive(7)
    app.main("--instapaper", "listen")
    assert app.synthesised == [] and api.archived() == []


def test_failing_parse_leaves_bookmark_unarchived_and_continues(app, api):
    api.bookmarks(bookmark(7), bookmark(8))
    api.routes[("GET", "/bookmarks/7/parse")] = (500, {"error": {"code": 0, "message": "boom"}})
    api.parse(8)
    api.archive(7)
    api.archive(8)
    app.main("--instapaper", "listen")
    assert api.archived() == ["/bookmarks/8/move"]


def test_empty_extracted_text_leaves_bookmark_unarchived(app, api):
    api.bookmarks(bookmark(7))
    api.parse(7, body="<html><body></body></html>")
    api.archive(7)
    app.main("--instapaper", "listen")
    assert app.synthesised == [] and api.archived() == []


def test_known_url_is_archived_without_synthesis(app, api):
    app.out.mkdir()
    (app.out / "episodes.json").write_text(json.dumps([{
        "id": "x", "url": "https://example.com/7", "title": "T", "file": "x.mp3",
        "bytes": 1, "seconds": 1, "published": "2026-01-01T00:00:00+00:00"}]))
    api.bookmarks(bookmark(7))
    api.archive(7)
    app.main("--instapaper", "listen")
    assert app.synthesised == []
    assert api.archived() == ["/bookmarks/7/move"]
    assert [r.path for r in api.requests if r.method == "GET"] == ["/bookmarks"]


def test_url_given_on_command_line_and_tagged_makes_one_episode(app, api):
    api.bookmarks(bookmark(7, url="https://example.com/a"))
    api.archive(7)
    app.main("https://example.com/a", "--instapaper", "listen")
    assert app.fetched == ["https://example.com/a"]
    assert len(app.episodes()) == 1
    assert api.archived() == ["/bookmarks/7/move"]


def test_two_tagged_bookmarks_with_one_url_make_one_episode(app, api):
    api.bookmarks(bookmark(7, url="https://example.com/a"), bookmark(8, url="https://example.com/a"))
    api.parse(7)
    api.archive(7)
    api.archive(8)
    app.main("--instapaper", "listen")
    assert len(app.synthesised) == 1
    assert len(app.episodes()) == 1
    assert api.archived() == ["/bookmarks/7/move", "/bookmarks/8/move"]


def test_crash_while_writing_episodes_json_keeps_the_old_file(app, api, monkeypatch):
    app.out.mkdir()
    old = json.dumps([{"id": "x", "url": "https://example.com/old", "title": "T", "file": "x.mp3",
                       "bytes": 1, "seconds": 1, "published": "2026-01-01T00:00:00+00:00"}])
    (app.out / "episodes.json").write_text(old)
    api.bookmarks(bookmark(7))
    api.parse(7)
    api.archive(7)

    def half_write(path, data, *args, **kwargs):
        with open(path, "w") as f:
            f.write(data[:10])
        raise OSError("disk full")

    monkeypatch.setattr(articles2pod.Path, "write_text", half_write)
    app.main("--instapaper", "listen")
    assert (app.out / "episodes.json").read_text() == old
    assert api.archived() == []


def test_bookmark_without_archived_field_is_processed(app, api):
    b = bookmark(7)
    del b["archived"]
    api.bookmarks(b)
    api.parse(7)
    api.archive(7)
    app.main("--instapaper", "listen")
    assert len(app.synthesised) == 1
    assert api.archived() == ["/bookmarks/7/move"]


def test_paywalled_and_unsupported_categories_are_skipped_not_archived(app, api):
    api.bookmarks(bookmark(7), bookmark(8, category=2), bookmark(9, category=3))
    api.parse(7, paywalled=True)
    for i in (7, 8, 9):
        api.archive(i)
    app.main("--instapaper", "listen")
    assert app.synthesised == [] and api.archived() == []
    assert not any(r.path in ("/bookmarks/8/parse", "/bookmarks/9/parse") for r in api.requests)


def test_rate_limit_at_parse_stops_remaining_bookmarks_but_writes_feed(app, api):
    api.bookmarks(bookmark(7), bookmark(8))
    api.routes[("GET", "/bookmarks/7/parse")] = (429, {"error": {"code": 0, "message": "slow down"}})
    api.parse(8)
    api.archive(8)
    app.main("--instapaper", "listen")
    assert api.archived() == []
    assert not any(r.path == "/bookmarks/8/parse" for r in api.requests)
    assert (app.out / "feed.xml").exists()


def test_archive_error_is_not_fatal(app, api):
    api.bookmarks(bookmark(7), bookmark(8))
    api.parse(7)
    api.parse(8)
    api.routes[("POST", "/bookmarks/7/move")] = (500, {"error": {"code": 0, "message": "boom"}})
    api.archive(8)
    app.main("--instapaper", "listen")
    assert len(app.episodes()) == 2
    assert api.archived() == ["/bookmarks/7/move", "/bookmarks/8/move"]


def test_missing_token_exits_before_anything_starts(app, api, monkeypatch, capsys):
    monkeypatch.delenv("INSTAPAPER_TOKEN")
    with pytest.raises(SystemExit) as err:
        app.main("--instapaper", "listen")
    assert err.value.code != 0
    assert "INSTAPAPER_TOKEN" in capsys.readouterr().err
    assert app.pools == 0 and app.synthesised == [] and api.requests == []


def test_401_exits_before_anything_starts(app, api, capsys):
    api.routes[("GET", "/bookmarks")] = (401, {"error": {"code": 0, "message": "bad token"}})
    with pytest.raises(SystemExit) as err:
        app.main("--instapaper", "listen")
    assert err.value.code != 0
    assert "revoked" in str(err.value.code)
    assert app.pools == 0 and app.synthesised == []


def test_429_on_listing_still_processes_urls(app, api, capsys):
    api.routes[("GET", "/bookmarks")] = (429, {"error": {"code": 0, "message": "slow down"}})
    app.main("https://example.com/a", "--instapaper", "listen")
    assert len(app.episodes()) == 1
    assert "429" in capsys.readouterr().err


def test_server_error_on_listing_still_processes_urls(app, api, capsys):
    api.routes[("GET", "/bookmarks")] = (503, {"error": {"code": 0, "message": "down"}})
    app.main("https://example.com/a", "--instapaper", "listen")
    assert len(app.episodes()) == 1
    assert "503" in capsys.readouterr().err


def test_network_error_on_listing_still_processes_urls(app, monkeypatch, capsys):
    monkeypatch.setattr(instapaper, "API", "http://127.0.0.1:9/api/2")  # discard port: refused
    app.main("https://example.com/a", "--instapaper", "listen")
    assert len(app.episodes()) == 1
    assert "skipping Instapaper bookmarks" in capsys.readouterr().err


def test_url_only_mode_needs_no_token_and_makes_no_api_calls(app, api, monkeypatch):
    monkeypatch.delenv("INSTAPAPER_TOKEN")
    app.main("https://example.com/a")
    assert [ep["url"] for ep in app.episodes()] == ["https://example.com/a"]
    assert api.requests == []


def test_no_urls_and_no_instapaper_is_a_usage_error(app, capsys):
    with pytest.raises(SystemExit) as err:
        app.main()
    assert err.value.code == 2
    assert "--instapaper" in capsys.readouterr().err


def test_text_drops_share_follow_and_newsletter_lines():
    html = ("<p>Share this article</p><p>0</p><p>Join the conversation</p><p>Follow us</p>"
            "<p>Add us as a preferred source on Google</p><p>Subscribe to our newsletter</p>"
            "<p>Real text.</p><p>We share this view in 3 ways.</p>")
    assert instapaper.text(html) == "Real text.\nWe share this view in 3 ways."


def test_text_drops_nav_forms_and_buttons():
    html = ("<nav><a>Home</a></nav><p>Kept.</p><form>Form content</form><button>Go</button>"
            "<aside>Ad</aside>")
    assert instapaper.text(html) == "Kept."


def test_text_drops_social_links_video_embeds_and_image_credits():
    html = ("<p>Facebook</p><p>X</p><p>Whatsapp</p><p>Latest Videos FromMusicRadar</p>"
            "<p>Watch full video here:</p><p>Get the MusicRadar Newsletter</p>"
            "<p>Want all the news, direct to your inbox? Sign up here.</p>"
            "<p>(Image credit: Getty Images)</p><p>Self Control (Official Music Video) - YouTube</p>"
            "<p>Watch On</p><p>Play C, then X.</p>")
    assert instapaper.text(html) == "Play C, then X."


# --review: write the text for a person to edit, then use the edited text next run.


def test_review_writes_text_without_synthesis_or_archiving(app, api):
    api.bookmarks(bookmark(7))
    api.parse(7, title="Parsed title", author={"name": "Ann"})
    api.archive(7)
    app.main("--instapaper", "listen", "--review")
    path = articles2pod.review_path(app.out, "https://example.com/7")
    assert path.read_text() == "Parsed title\nAnn\n\n" + "\n".join(PARAGRAPHS) + "\n"
    assert app.synthesised == [] and api.archived() == [] and app.pools == 0
    assert not (app.out / "episodes.json").exists()


def test_edited_review_file_is_used_then_removed(app, api):
    api.bookmarks(bookmark(7))
    api.archive(7)
    path = articles2pod.review_path(app.out, "https://example.com/7")
    path.parent.mkdir(parents=True)
    path.write_text("Fixed title\n\n\nOnly this.\n")
    app.main("--instapaper", "listen")
    assert app.synthesised == [("Fixed title", None, "Only this.")]
    assert "/bookmarks/7/parse" not in [r.path for r in api.requests]
    assert api.archived() == ["/bookmarks/7/move"]
    assert not path.exists()


def test_review_keeps_an_edited_file(app, api):
    api.bookmarks(bookmark(7))
    api.parse(7)
    path = articles2pod.review_path(app.out, "https://example.com/7")
    path.parent.mkdir(parents=True)
    path.write_text("Mine\n\n\nEdited.\n")
    app.main("--instapaper", "listen", "--review")
    assert path.read_text() == "Mine\n\n\nEdited.\n"


def test_review_file_emptied_of_text_makes_no_episode(app, api):
    api.bookmarks(bookmark(7))
    api.archive(7)
    path = articles2pod.review_path(app.out, "https://example.com/7")
    path.parent.mkdir(parents=True)
    path.write_text("Title\n\n\n")
    app.main("--instapaper", "listen")
    assert app.synthesised == [] and api.archived() == []


def test_review_works_for_urls_too(app, api):
    app.main("https://example.com/a", "--review")
    path = articles2pod.review_path(app.out, "https://example.com/a")
    assert path.read_text().startswith("Fetched title\n\n\n")
    path.write_text("Fetched title\n\n\nShorter.\n")
    app.main("https://example.com/a")
    assert app.synthesised == [("Fetched title", None, "Shorter.")]
    assert app.fetched == ["https://example.com/a"]


def test_text_drops_lines_that_are_mostly_links():
    html = ('<ul><li>Here are the <a href="/p">best digital pianos for beginners</a></li>'
            '<li><a href="/a">Daniel Griffiths</a></li></ul>'
            '<p>Read <a href="/r">the full report</a>.</p>'
            '<p>See <a href="/x">this</a> and that in a sentence that runs on</p>'
            '<h2><a href="#s">A linked heading</a></h2><p><a name="top">Anchor, not link</a></p>')
    assert instapaper.text(html) == ("Read the full report.\n"
                                     "See this and that in a sentence that runs on\n"
                                     "A linked heading\nAnchor, not link")


def test_text_drops_list_items_a_third_linked_but_keeps_paragraphs():
    html = ('<li>Explore our pick of the <a href="/c">best Casio keyboards</a></li>'
            '<li>Use the uv tool to install <a href="/u">dependencies</a></li>'
            '<p>Explore our pick of the <a href="/c">best Casio keyboards</a></p>')
    assert instapaper.text(html) == ("Use the uv tool to install dependencies\n"
                                     "Explore our pick of the best Casio keyboards")


def test_text_drops_furniture_found_in_saved_articles():
    junk = ["29 min read", "Link Copied!", "Loading …", "Sorry, no results were found.",
            "Your browser does not support the audio element.", "Playback speed:", "REG AD",
            "Video Ad Feedback", "2:30 • Source: CNN", "© Copyright 2026 by Armin Ronacher.",
            "© 2026 Kiatoto. All rights reserved.", "This entry was tagged ai, engineering and thoughts",
            "A rack of disks. Photo courtesy Floppy Disk Fever", "Illustration by Katharina Brenner",
            "close Cancel email link share Share bookmark Save"]
    kept = ["Copying files is slow.", "The ad market collapsed in 2023.",
            "He saved the link and shared it by email with the team."]
    html = "".join(f"<p>{line}</p>" for line in junk + kept)
    assert instapaper.text(html) == "\n".join(kept)


def test_text_keeps_list_context_for_a_block_inside_a_list_item():
    html = ('<ul><li><p>Explore our pick of the <a href="/c">best Casio keyboards</a></p></li></ul>'
            '<p>Explore our pick of the <a href="/c">best Casio keyboards</a></p>')
    assert instapaper.text(html) == "Explore our pick of the best Casio keyboards"
