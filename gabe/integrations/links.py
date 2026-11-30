"""Find links in email and fetch the pages they point to, as readable text.

Only public http(s) addresses are fetched: every hop of a redirect is checked so a
link can't reach this machine or the local network.
"""

from __future__ import annotations

import html
import ipaddress
import re
import socket
from urllib.parse import urljoin, urlsplit

MAX_LINKS = 60
MAX_PAGE_BYTES = 2_000_000
MAX_PAGE_CHARS = 20_000
MAX_REDIRECTS = 5
TIMEOUT = 15.0
USER_AGENT = "Mozilla/5.0 (compatible; Gabe/0.1; +link-preview)"

_HREF = re.compile(r"""(?is)<a\b[^>]*?\bhref\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))[^>]*>(.*?)</a>""")
_BARE_URL = re.compile(r"""https?://[^\s<>"'\])}]+""")
_TITLE = re.compile(r"(?is)<title[^>]*>(.*?)</title>")


def _text(fragment: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def _clean_url(url: str) -> str | None:
    url = html.unescape(url.strip()).rstrip(".,;:!?")
    return url if urlsplit(url).scheme in ("http", "https") and urlsplit(url).hostname else None


def links_in_html(markup: str, base: str | None = None) -> list[dict[str, str]]:
    out = []
    for m in _HREF.finditer(markup):
        raw = next(g for g in m.group(1, 2, 3) if g is not None)
        url = _clean_url(urljoin(base, raw) if base else raw)
        if url:
            out.append({"text": _text(m.group(4))[:200], "url": url})
    return out


def links_in_text(text: str) -> list[dict[str, str]]:
    return [{"text": "", "url": u} for u in (_clean_url(m) for m in _BARE_URL.findall(text)) if u]


def dedupe(links: list[dict[str, str]], limit: int = MAX_LINKS) -> list[dict[str, str]]:
    """First occurrence of each URL wins, but a later one with link text fills in an empty one."""
    seen: dict[str, dict[str, str]] = {}
    for link in links:
        prev = seen.get(link["url"])
        if prev is None:
            seen[link["url"]] = dict(link)
        elif not prev["text"] and link["text"]:
            prev["text"] = link["text"]
    return list(seen.values())[:limit]


def _check_public(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("Only http and https links can be opened.")
    host = parts.hostname
    try:
        infos = socket.getaddrinfo(host, parts.port or (443 if parts.scheme == "https" else 80),
                                   type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise ValueError(f"Couldn't find {host}.") from e
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%", 1)[0])
        if not ip.is_global or ip.is_multicast:
            raise ValueError(f"{host} is on a private or local network; Gabe only opens public links.")


def html_to_text(markup: str) -> str:
    markup = re.sub(r"(?is)<(script|style|noscript|svg|head)\b.*?</\1>", "", markup)
    markup = re.sub(r"(?is)<!--.*?-->", "", markup)
    markup = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|h[1-6]|section|article|header|footer)>", "\n", markup)
    text = html.unescape(re.sub(r"<[^>]+>", "", markup))
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def fetch_page(url: str, client=None) -> dict:
    """GET a public page and return its title, readable text and links."""
    import httpx

    own = client is None
    client = client or httpx.Client(timeout=TIMEOUT, follow_redirects=False,
                                    headers={"User-Agent": USER_AGENT, "Accept": "text/html,text/plain;q=0.9,*/*;q=0.5"})
    try:
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            _check_public(current)
            with client.stream("GET", current) as resp:
                if resp.is_redirect and resp.headers.get("location"):
                    current = urljoin(current, resp.headers["location"])
                    continue
                kind = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                body = b""
                if kind.startswith("text/") or kind in ("", "application/xhtml+xml", "application/json"):
                    for chunk in resp.iter_bytes():
                        body += chunk
                        if len(body) >= MAX_PAGE_BYTES:
                            break
                status, encoding = resp.status_code, resp.encoding or "utf-8"
            break
        else:
            raise ValueError("Too many redirects.")
    finally:
        if own:
            client.close()

    out: dict = {"url": url, "final_url": current, "status": status, "content_type": kind or None}
    if not body:
        out["text"] = f"[{kind or 'unknown'} content, not shown]" if kind else ""
        return out
    raw = body.decode(encoding, errors="replace")
    if kind in ("text/html", "application/xhtml+xml") or (not kind and "<html" in raw[:2000].lower()):
        title = _TITLE.search(raw)
        out["title"] = _text(title.group(1)) if title else None
        text, links = html_to_text(raw), dedupe(links_in_html(raw, base=current))
    else:
        text, links = raw.strip(), dedupe(links_in_text(raw))
    truncated = len(text) > MAX_PAGE_CHARS
    out["text"] = text[:MAX_PAGE_CHARS] + ("\n[...truncated]" if truncated else "")
    out["links"] = links
    return out
