"""Minimal Instapaper API client: standard library only."""
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

API = "https://www.instapaper.com/api/2"


class InstapaperError(Exception):
    def __init__(self, status, message):
        super().__init__(f"Instapaper {status}: {message}")
        self.status = status


def _request(token, method, path, body=None):
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json",
               "User-Agent": "articles2pod"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(API + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
    except urllib.error.HTTPError as e:
        try:
            message = json.load(e)["error"]["message"]
        except (ValueError, KeyError, TypeError):
            message = e.reason
        raise InstapaperError(e.code, message) from e
    return json.loads(raw) if raw else None


def tagged(token, tag):
    found = []
    while True:
        query = urllib.parse.urlencode(
            {"section": "tag", "tag": tag, "limit": 500, "offset": len(found)})
        page = _request(token, "GET", f"/bookmarks?{query}")
        found += page["bookmarks"]
        if not page["bookmarks"] or len(found) >= page["total"]:
            return found


def parse(token, bookmark_id):
    result = _request(token, "GET", f"/bookmarks/{bookmark_id}/parse")
    meta, content = result["metadata"], result["content"]
    author = (meta.get("author") or {}).get("name") or None
    return meta.get("title"), author, content["body"], bool(content.get("paywalled"))


def archive(token, bookmark_id):
    _request(token, "POST", f"/bookmarks/{bookmark_id}/move", {"section": "archive"})


def retag(token, bookmark, old, new):
    remove = [{"id": t["id"]} for t in bookmark.get("tags", []) if t["name"].lower() == old.lower()]
    _request(token, "POST", f"/bookmarks/{bookmark['id']}/tags",
             {"remove_tags": remove, "add_tags": [{"name": new}]})


class _TextParser(HTMLParser):
    BLOCKS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote", "pre", "div", "br",
              "tr", "td", "th", "figure", "figcaption", "section", "article", "dt", "dd", "hr",
              "caption", "table"}  # hidden blocks still end the line before them
    # tables and figures (images, charts, infographics) read aloud cell by cell are noise;
    # the URL path drops them too
    HIDDEN = {"script", "style", "nav", "aside", "footer", "form", "button", "svg", "noscript",
              "table", "figure"}

    HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self):
        super().__init__()
        self.lines, self.hidden, self.link, self.items = [_Line()], 0, 0, 0

    def handle_starttag(self, tag, attrs):
        if tag in self.HIDDEN:
            self.hidden += 1
        if tag in self.BLOCKS:
            self.items += tag == "li"
            # a block nested in a list item, such as <li><p>, is still part of the item
            self.lines.append(_Line(heading=tag in self.HEADINGS, item=self.items > 0))
        elif tag == "a" and dict(attrs).get("href"):
            self.link += 1

    def handle_endtag(self, tag):
        if tag in self.HIDDEN:
            self.hidden = max(0, self.hidden - 1)  # a stray closing tag must not hide the rest
        if tag in self.BLOCKS:
            if tag == "li":
                self.items = max(0, self.items - 1)
            self.lines.append(_Line(item=self.items > 0))
        elif tag == "a":
            self.link = max(0, self.link - 1)

    def handle_data(self, data):
        if not self.hidden:
            self.lines[-1].text += data
            if self.link:
                self.lines[-1].linked_words += len(data.split())


class _Line:
    def __init__(self, heading=False, item=False):
        self.text, self.linked_words, self.heading, self.item = "", 0, heading, item

    def mostly_links(self):
        """A line such as 'Here are the best pianos': no closing punctuation, and half or more
        of it linked (a third for a list item). A heading or a sentence with links is not."""
        words = self.text.split()
        share = 3 if self.item else 2
        return (not self.heading and self.linked_words * share >= len(words)
                and not words[-1].endswith((".", "!", "?", ":", ";", ",", '"', "”", "’")))


# A whole line that is page furniture rather than article: a share, follow or newsletter
# prompt, a social network name, a video embed, an image credit or a bare counter.
_JUNK = re.compile("|".join([
    r"[\W\d_]*",  # no letters at all: a counter, a percentage, a chart value
    r"(share|tweet|email|print|save|copy link)( this( article| story| post)?)?",
    r"(share|follow|find|like) us( on .*)?",
    r"join the (conversation|discussion)",
    r"add us as a preferred source.*",
    r"(subscribe|sign up)( to| for)? (our|the) newsletter.*",
    r"get the .* newsletter",
    r".*\bsign up here",
    r"subscribe|sign up|advertisement|sponsored( content)?|read more",
    r"related( articles| stories)?|(\d+ )?comments?|leave a comment",
    r"facebook|(?-i:X)|twitter|whatsapp|pinterest|flipboard|instagram|linkedin|reddit|threads|bluesky",
    r"latest videos from.*|watch (on|full video here)|.* - youtube",
    r"\(?(image|photo|picture) credit:.*",
    r"you must confirm your public display name.*",
    r"please logout and then login again.*",
    # found testing a sample of saved articles
    r"\d+ min(ute)?s? read|link copied|loading( …|\.\.\.)?|sorry, no results were found",
    r"your browser does not support the (audio|video) element|playback speed",
    r"(reg |video )?ad( feedback)?",
    r"\d+:\d\d • .*",  # a video duration and source
    r"(©|copyright\b).*|.*\ball rights reserved",
    r"this entry was tagged .*",
    r".*\bphotos? courtesy\b.*|(photo|photograph|illustration)s? by [^.]*",
    # a row of sharing buttons: "close Cancel email link share Share bookmark Save"
    r"((close|cancel|email|link|share|bookmark|save|print|copy|tweet|facebook|twitter|whatsapp"
    r"|linkedin|reddit|pinterest)\b\W*){2,}",
]), re.IGNORECASE)


def _junk(line):
    return bool(_JUNK.fullmatch(line.rstrip(".!:")))


def text(html):
    """Plain text from the parsed HTML: one line per block element, inline tags stay in the line.

    Drops navigation, forms and buttons, lines that are mostly links, and lines that only ask
    the reader to share, follow or subscribe."""
    parser = _TextParser()
    parser.feed(html)
    parser.close()
    lines = (" ".join(line.text.split()) for line in parser.lines
             if line.text.strip() and not line.mostly_links())
    return "\n".join(line for line in lines if not _junk(line))
