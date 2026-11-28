import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import numpy as np
import pytest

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

    def archived(self):
        return [r.path for r in self.requests if r.method == "POST"]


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
            route = fake.routes.get((request.method, path), (404, {"message": "no such route"}))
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


def test_text_inline_tags_do_not_split_a_line():
    html = '<p>A <a href="https://example.com">link</a>, <em>emphasis</em> and <code>code</code>.</p>'
    assert instapaper.text(html) == "A link, emphasis and code."


def test_text_unescapes_entities_and_collapses_whitespace():
    assert instapaper.text("<p>Fish &amp;\n   chips   &lt;3</p>") == "Fish & chips <3"


def test_text_drops_script_style_and_empty_blocks():
    html = "<style>p {color: red}</style><p></p><p>Kept.</p><script>var x = 1;</script><div> </div>"
    assert instapaper.text(html) == "Kept."


def test_text_of_empty_html_is_empty():
    assert instapaper.text("<html><body></body></html>") == ""


def test_archive_posts_move_to_archive(api):
    api.archive(7, on_request=(200, {}))
    instapaper.archive("tok", 7)
    request = api.requests[0]
    assert request.headers["Authorization"] == "Bearer tok"
    assert request.headers["Content-Type"] == "application/json"
    assert json.loads(request.body) == {"section": "archive"}


def test_error_carries_status_and_message(api):
    api.routes[("GET", "/bookmarks")] = (429, {"message": "slow down"})
    with pytest.raises(instapaper.InstapaperError, match="slow down") as err:
        instapaper.tagged("tok", "listen")
    assert err.value.status == 429


def test_error_without_message_uses_reason(api):
    api.routes[("GET", "/bookmarks")] = (401, "not an object")
    with pytest.raises(instapaper.InstapaperError) as err:
        instapaper.tagged("tok", "listen")
    assert err.value.status == 401
    assert "Unauthorized" in str(err.value)
