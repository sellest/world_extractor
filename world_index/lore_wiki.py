"""
Read-only lookup against the Forgotten Realms wiki (MediaWiki, no auth).

Nothing here touches a vault or a world database: this is published lore,
fetched live and never stored. It answers "what does the published setting
say about X" — a different question from what any world's notes say, and
deliberately kept on the other side of that line.

Two things the wiki does NOT give us, both measured against the live API
rather than assumed, because they shape everything below:

  * Search returns no snippets. `list=search` with srprop=snippet, and the
    core REST /search/page endpoint, both come back with "" / null on this
    wiki — titles and word counts are all there is. So `search` does one
    extra batched request to open every hit and take its first sentence;
    without that a result list is unjudgeable.
  * prop=extracts (clean plaintext) is not installed, and the Wikipedia-style
    /api/rest_v1/ endpoints answer 403. Raw wikitext is the only usable
    source, so `wikitext_to_markdown` below is not a nicety — it is the only
    way to get readable text out of this wiki.

Content is CC BY-SA; `page()` returns the source url so an answer can cite it.
"""
from __future__ import annotations

import html
import re
import time
from dataclasses import dataclass, field

import requests

WIKI = "https://forgottenrealms.fandom.com"
API = f"{WIKI}/api.php"
USER_AGENT = "world-extractor/0.1 (personal D&D campaign tool)"

TIMEOUT = 20
MIN_INTERVAL = 0.34          # courtesy throttle: the API documents no limit
MAX_SEARCH_LIMIT = 20
SUMMARY_TITLES = 8           # hits to open for a first sentence, in one request
MAX_PAGE_CHARS = 12000       # per page() call; paged via offset, like read_note
MAX_BATCH_TITLES = 50        # MediaWiki's own cap on titles= per request

#: Sections that are pure citation apparatus — dropping them is the single
#: biggest token saving on a long article, and none of it is lore.
DROP_SECTIONS = {
    "references", "appendix", "appearances", "external links", "further reading",
    "notes", "see also", "gallery", "sources", "bibliography", "connections",
    "credits", "index",
}

#: Templates whose *text* carries meaning in an infobox value. Everything
#: else is stripped: hatnotes, citations, formatting shims.
KEEP_TEMPLATES = {"former", "formerly"}

#: Infobox fields holding a file name or a layout hint rather than a fact.
DROP_FIELDS = {"image", "image2", "imagesize", "image size", "imagewidth",
               "width", "align", "float", "pixels"}


class WikiError(RuntimeError):
    """Anything that stops a lookup: network, HTTP, or a malformed reply."""


@dataclass
class Session:
    """One requests.Session plus the throttle clock and a per-process page
    cache. Repeat lookups within a conversation are common — search opens a
    page for its summary, then the user asks to read that same page — and
    cost nothing this way."""
    http: requests.Session = field(default_factory=requests.Session)
    last_call: float = 0.0
    wikitext: dict[str, tuple[str, str]] = field(default_factory=dict)

    def get(self, params: dict) -> dict:
        wait = MIN_INTERVAL - (time.monotonic() - self.last_call)
        if wait > 0:
            time.sleep(wait)
        params = {**params, "format": "json", "formatversion": "2"}
        try:
            r = self.http.get(API, params=params, timeout=TIMEOUT,
                              headers={"User-Agent": USER_AGENT})
            r.raise_for_status()
            return r.json()
        except requests.RequestException as e:
            raise WikiError(f"{WIKI} unreachable: {e}") from e
        except ValueError as e:
            raise WikiError(f"{WIKI} returned something that is not JSON: {e}") from e
        finally:
            self.last_call = time.monotonic()


_session = Session()


# --- wikitext -> text ------------------------------------------------------

_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_REF_PAIR_RE = re.compile(r"<ref[^>/]*>.*?</ref\s*>", re.DOTALL | re.IGNORECASE)
_REF_SELF_RE = re.compile(r"<ref[^>]*/\s*>", re.IGNORECASE)
_CONTAINER_RE = re.compile(
    r"<(gallery|table|div|imagemap|poem|score|timeline)\b[^>]*>.*?</\1\s*>",
    re.DOTALL | re.IGNORECASE)
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
_MAGIC_RE = re.compile(r"__[A-Z]+__")
_HEADING_RE = re.compile(r"^(={2,6})\s*(.*?)\s*\1\s*$", re.MULTILINE)
_BLANKS_RE = re.compile(r"\n{3,}")
_TABLE_RE = re.compile(r"^\{\|.*?^\|\}", re.DOTALL | re.MULTILINE)
_LINK_RE = re.compile(r"\[\[([^\[\]|]*\|)?([^\[\]|]*)\]\]")
_CATEGORY_RE = re.compile(r"\[\[Category:[^\[\]]*\]\]", re.IGNORECASE)
_EXTLINK_RE = re.compile(r"\[(?:https?|//)\S+?(?:\s+([^\]]*))?\]")
#: A stripped `{{Pronounce|…}}` leaves "the Zhentarim () also known as" behind.
_EMPTY_PARENS_RE = re.compile(r" *\(\s*[,;:]*\s*\)")
#: Emphasis is soft-wrapped across lines in real articles ("'''Black\nNetwork'''"),
#: so `.` alone misses it — but it never spans a paragraph break, and bounding it
#: there stops one unpaired marker from italicising the rest of the page.
_BOLD_RE = re.compile(r"'''((?:(?!\n\n).)+?)'''", re.DOTALL)
_ITALIC_RE = re.compile(r"''((?:(?!\n\n).)+?)''", re.DOTALL)
#: Removing a template mid-sentence closes the gap it leaves: 150-odd templates
#: on a long article otherwise means 150 double spaces and stranded commas.
_RUN_RE = re.compile(r"[^\S\n]{2,}")
_ORPHAN_PUNCT_RE = re.compile(r"[^\S\n]+([,.;:!?)])")


def _strip_balanced(text: str, open_: str, close: str,
                    keep: set[str] | None = None) -> str:
    """Removes every `open_ … close` run, honouring nesting.

    Regex cannot do this: `{{Cite book/{{X}}|3}}` nests, and a non-greedy
    match stops at the first inner close, leaving a stray `}}`. `keep` names
    templates (lowercased, up to the first `|`) whose body is replaced by
    `(name)` instead of dropped — `{{former}}` is the reason, since "former
    base" and "base" are different facts.
    """
    out, i, n = [], 0, len(text)
    while i < n:
        if text.startswith(open_, i):
            depth, j = 1, i + len(open_)
            while j < n and depth:
                if text.startswith(open_, j):
                    depth, j = depth + 1, j + len(open_)
                elif text.startswith(close, j):
                    depth, j = depth - 1, j + len(close)
                else:
                    j += 1
            if depth:                      # unbalanced: keep the rest verbatim
                out.append(text[i:])
                break
            body = text[i + len(open_):j - len(close)]
            name = body.split("|", 1)[0].strip().lower()
            if keep and name in keep:
                out.append(f"({name})")
            i = j
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def _drop_media(text: str) -> str:
    """Removes `[[File:…]]` / `[[Image:…]]`, honouring nested brackets — their
    captions routinely hold links of their own, so a flat regex would leave
    the trailing `]]` behind."""
    out, i, n = [], 0, len(text)
    lower = text.lower()
    while i < n:
        if lower.startswith("[[file:", i) or lower.startswith("[[image:", i):
            depth, j = 1, i + 2
            while j < n and depth:
                if text.startswith("[[", j):
                    depth, j = depth + 1, j + 2
                elif text.startswith("]]", j):
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
            i = j if not depth else n
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def _links_to_text(text: str) -> str:
    """`[[A|B]]` -> B, `[[A]]` -> A, `[url label]` -> label. Media and
    category links are removed rather than flattened."""
    text = _CATEGORY_RE.sub("", _drop_media(text))
    text = _LINK_RE.sub(lambda m: m.group(2), text)
    return _EXTLINK_RE.sub(lambda m: m.group(1) or "", text)


def clean_inline(text: str) -> str:
    """One infobox value or one sentence: no refs, no templates, no markup."""
    text = _REF_PAIR_RE.sub("", _COMMENT_RE.sub("", text))
    text = _REF_SELF_RE.sub("", text)
    text = _strip_balanced(text, "{{", "}}", keep=KEEP_TEMPLATES)
    text = _links_to_text(text)
    text = _BR_RE.sub("\n", text)
    text = _TAG_RE.sub("", text)
    text = _EMPTY_PARENS_RE.sub("", html.unescape(text))
    text = _ITALIC_RE.sub(r"\1", _BOLD_RE.sub(r"\1", text))
    lines = [_RUN_RE.sub(" ", ln).strip(" \t*,;") for ln in _tidy_spacing(text).splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _emphasis(mark: str):
    """Replacement that moves whitespace out of the emphasis span.

    Articles really do contain `the''' Keep of the Far Hills'''`, and markdown
    will not render `**` that sits against a word — so copying the wiki's
    placement verbatim leaks literal asterisks into the answer.
    """
    def repl(m: re.Match) -> str:
        inner = m.group(1)
        core = inner.strip()
        if not core:
            return inner
        lead = inner[:len(inner) - len(inner.lstrip())]
        trail = inner[len(inner.rstrip()):]
        return f"{lead}{mark}{core}{mark}{trail}"
    return repl


def _tidy_spacing(text: str) -> str:
    """Closes the gaps template removal leaves, without touching indentation:
    a leading space in wikitext means preformatted, and list markers matter."""
    out = []
    for line in text.splitlines():
        lead = line[:len(line) - len(line.lstrip())]
        body = _ORPHAN_PUNCT_RE.sub(r"\1", _RUN_RE.sub(" ", line.lstrip()))
        out.append((lead + body).rstrip())
    return "\n".join(out)


def _split_params(body: str) -> list[str]:
    """Top-level `|` split: pipes inside nested templates and links are not
    separators. Callers strip refs first, so `<ref name="a|b">` is gone."""
    parts, buf, depth = [], [], 0
    i, n = 0, len(body)
    while i < n:
        two = body[i:i + 2]
        if two in ("{{", "[["):
            depth, i = depth + 1, i + 2
            buf.append(two)
        elif two in ("}}", "]]"):
            depth, i = max(depth - 1, 0), i + 2
            buf.append(two)
        elif body[i] == "|" and depth == 0:
            parts.append("".join(buf))
            buf, i = [], i + 1
        else:
            buf.append(body[i])
            i += 1
    parts.append("".join(buf))
    return parts


def parse_infobox(wikitext: str) -> tuple[dict[str, str], str]:
    """Pulls the leading infobox out, returning (fields, remaining wikitext).

    The infobox is the first top-level template carrying at least three
    `key = value` parameters. That test distinguishes it from the hatnotes
    that usually sit above it (`{{Distinguish|X}}`, `{{Otheruses4|…|…|…}}`)
    without hard-coding the name of every infobox template on the wiki —
    there are dozens, and they are renamed. Empty fields are dropped;
    multi-valued ones keep their `<br/>` separated parts one per line,
    because that is how the wiki records "current, then former".
    """
    text = _REF_SELF_RE.sub("", _REF_PAIR_RE.sub("", _COMMENT_RE.sub("", wikitext)))
    i = 0
    while (start := text.find("{{", i)) != -1:
        depth, j = 1, start + 2
        while j < len(text) and depth:
            if text.startswith("{{", j):
                depth, j = depth + 1, j + 2
            elif text.startswith("}}", j):
                depth, j = depth - 1, j + 2
            else:
                j += 1
        if depth:
            break
        fields: dict[str, str] = {}
        for param in _split_params(text[start + 2:j - 2])[1:]:
            if "=" not in param:
                continue
            key, _, value = param.partition("=")
            key = re.sub(r"\s+", " ", key.strip().lower().replace("_", " "))
            value = clean_inline(value)
            if key and value and key not in DROP_FIELDS:
                fields[key] = value
        if len(fields) >= 3:
            return fields, text[:start] + text[j:]
        i = j
    return {}, text


def _drop_ref_sections(markdown: str) -> str:
    """Removes every DROP_SECTIONS heading and the text under it, up to the
    next heading of the same or shallower level."""
    out: list[str] = []
    skip_depth: int | None = None
    for line in markdown.splitlines():
        m = re.match(r"^(#{2,7})\s+(.*)$", line)
        if m:
            depth, title = len(m.group(1)), m.group(2).strip().lower()
            if skip_depth is not None and depth <= skip_depth:
                skip_depth = None
            if title in DROP_SECTIONS:
                skip_depth = depth
                continue
        if skip_depth is None:
            out.append(line)
    return "\n".join(out)


def wikitext_to_markdown(wikitext: str) -> str:
    """Article body as readable markdown: citations, templates, media and
    reference sections removed; headings one level deeper than the title."""
    text = _COMMENT_RE.sub("", wikitext)
    text = _REF_SELF_RE.sub("", _REF_PAIR_RE.sub("", text))
    text = _CONTAINER_RE.sub("", text)
    text = _TABLE_RE.sub("", text)
    text = _strip_balanced(text, "{{", "}}", keep=KEEP_TEMPLATES)
    text = _links_to_text(text)
    text = _MAGIC_RE.sub("", text)
    text = _HEADING_RE.sub(
        lambda m: "\n" + "#" * (len(m.group(1)) + 1) + " " + m.group(2), text)
    text = _BR_RE.sub("\n", text)
    text = _TAG_RE.sub("", text)
    text = _EMPTY_PARENS_RE.sub("", html.unescape(text))
    text = _ITALIC_RE.sub(_emphasis("*"), _BOLD_RE.sub(_emphasis("**"), text))
    return _BLANKS_RE.sub("\n\n", _drop_ref_sections(_tidy_spacing(text))).strip()


def first_sentence(markdown: str, limit: int = 220) -> str:
    """Opening sentence of an article, for annotating a search hit."""
    body = "\n".join(ln for ln in markdown.splitlines()
                     if ln.strip() and not ln.startswith("#"))
    if not body.strip():
        return ""
    m = re.search(r"(?<=[.!?])\s", body)
    sentence = " ".join((body[:m.start() + 1] if m else body).split())
    if len(sentence) <= limit:
        return sentence
    return sentence[:limit].rsplit(" ", 1)[0] + "…"


# --- API calls -------------------------------------------------------------

def _fetch_wikitext(titles: list[str], session: Session) -> dict[str, tuple[str, str]]:
    """asked title -> (resolved title, wikitext), for up to 50 titles in ONE
    request. Redirects are followed, so the key is what was asked for and the
    first element is where it landed — those disagree often enough to matter
    ("Manshoon" vs a redirect to a longer article title)."""
    wanted = [t for t in dict.fromkeys(titles) if t not in session.wikitext]
    for batch in (wanted[i:i + MAX_BATCH_TITLES]
                  for i in range(0, len(wanted), MAX_BATCH_TITLES)):
        data = session.get({
            "action": "query", "prop": "revisions", "rvprop": "content",
            "rvslots": "main", "titles": "|".join(batch), "redirects": "1",
        })
        query = data.get("query", {})
        normalized = {n["from"]: n["to"] for n in query.get("normalized", [])}
        redirects = {r["from"]: r["to"] for r in query.get("redirects", [])}
        by_title = {}
        for p in query.get("pages", []):
            if "missing" in p or not p.get("revisions"):
                continue
            by_title[p["title"]] = p["revisions"][0]["slots"]["main"].get("content", "")
        for asked in batch:
            landed = normalized.get(asked, asked)
            landed = redirects.get(landed, landed)
            if landed in by_title:
                session.wikitext[asked] = (landed, by_title[landed])
    return {t: session.wikitext[t] for t in titles if t in session.wikitext}


def search(query: str, limit: int = 8, offset: int = 0, summaries: bool = True,
           session: Session | None = None) -> dict:
    """Wiki search. Because this wiki returns no snippets, the top hits are
    opened in one batched request and annotated with their first sentence,
    unless `summaries` is off.

    There is no result total: this wiki omits `searchinfo` even when asked
    for it, so `more` (derived from the API's own continuation token) is all
    that can honestly be said about what lies past `limit`.
    """
    if not query.strip():
        raise ValueError("search needs a query")
    limit = max(1, min(limit, MAX_SEARCH_LIMIT))
    session = session or _session
    data = session.get({"action": "query", "list": "search", "srsearch": query,
                        "srlimit": limit, "sroffset": max(0, offset),
                        "srprop": "wordcount"})
    hits = [{"title": h["title"], "pageid": h["pageid"],
             "wordcount": h.get("wordcount", 0), "summary": ""}
            for h in data.get("query", {}).get("search", [])]
    if summaries and hits:
        fetched = _fetch_wikitext([h["title"] for h in hits[:SUMMARY_TITLES]], session)
        for hit in hits:
            landed = fetched.get(hit["title"])
            if landed:
                _, body = parse_infobox(landed[1])
                hit["summary"] = first_sentence(wikitext_to_markdown(body))
    return {"query": query, "hits": hits, "offset": max(0, offset),
            "more": "continue" in data}


def page(title: str, offset: int = 0, limit: int = MAX_PAGE_CHARS,
         session: Session | None = None) -> dict:
    """One article: infobox fields, then the body as markdown, paged.

    `title` may be a page title or a numeric pageid (as printed by search)."""
    if not title.strip():
        raise ValueError("page needs a title")
    session = session or _session
    key = title.strip()
    if key.isdigit():
        data = session.get({"action": "query", "prop": "info", "pageids": key})
        pages = data.get("query", {}).get("pages", [])
        if not pages or "missing" in pages[0]:
            return {"title": key, "missing": True}
        key = pages[0]["title"]

    fetched = _fetch_wikitext([key], session)
    if key not in fetched:
        return {"title": key, "missing": True}
    landed, wikitext = fetched[key]
    infobox, body = parse_infobox(wikitext)
    markdown = wikitext_to_markdown(body)

    offset, limit = max(0, offset), max(1, limit)
    window = markdown[offset:offset + limit]
    return {
        "title": landed,
        "redirected_from": key if landed != key else None,
        "url": f"{WIKI}/wiki/" + landed.replace(" ", "_"),
        "infobox": infobox,
        "text": window,
        "offset": offset,
        "total_chars": len(markdown),
        "returned_chars": len(window),
    }
