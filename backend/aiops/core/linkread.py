"""Reads a job posting from a link: the page's text, or — when the posting is a picture, as it often is — the pictures themselves.

Any public site may be given (the allowed list is a later refinement). That freedom is safe only if the SERVER cannot be turned against its own
network, so what is refused is not a site but an address: only http/https on the usual ports, no credentials in the link, and every address a
name resolves to (and every redirect, frame and picture it leads to) must be a public one — never loopback, private, link-local (cloud
metadata), carrier-grade or reserved. Time, size and count are capped. Nothing about the person is sent: the request carries a generic agent
name and, for a frame or picture, the page's own address as the referer (as a browser would).

What comes back is the raw material for the existing readers (text -> the text reader, pictures -> the picture reader), which check what the
model says against it; this module decides only WHICH of the two to hand over:
- a page that keeps its posting in a frame (job boards do) is read through that frame, and the outer page's menus are left out
- a frame or page with enough text is read as text; otherwise, if it holds pictures that are big enough to be a posting, as pictures
"""
from __future__ import annotations

import ipaddress
import re
import socket
import time
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import httpx

UA = "Mozilla/5.0 (compatible; AIOps-LinkReader/1.0)"  # generic: no name, no address of the person
TIMEOUT_S = 10.0
MAX_REDIRECTS = 3
RETRY_DELAY_S = 0.6  # a site that stumbles once (a timeout, a 5xx, a rate limit) is asked once more
MAX_HTML_BYTES = 2_000_000
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_FRAMES = 3
MAX_IMAGES = 6
MAX_CANDIDATES = 12
MIN_IMAGE_BYTES = 30_000  # smaller ones are icons, logos and spacers
MIN_TEXT_CHARS = 300  # a page with less text than this is read by its pictures, if it has any
MAX_TEXT_CHARS = 19_000  # the text reader takes 20,000: room for the title
SKIP_IMAGE = re.compile(r"logo|icon|sprite|btn|button|ico_|favicon|blank|pixel|loading|avatar|profile|ad[_-]?banner", re.I)
BLOCKS = {"p", "div", "li", "tr", "br", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section", "article", "ul", "ol", "dd", "dt", "dl", "hr"}
SKIP_TAGS = {"script", "style", "noscript", "template", "svg", "head"}


class LinkError(ValueError):
    """The link could not be read; the message says why (it is shown to the person)."""


class _Transient(LinkError):
    """A failure that may pass by itself: worth one more try."""


def _is_public(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not addr.is_multicast


def check_url(url: str, resolver=socket.getaddrinfo) -> str:
    """-> the link, normalised; or LinkError. Refuses by ADDRESS, not by site."""
    url = (url or "").strip()
    if not url or len(url) > 2000:
        raise LinkError("링크가 비어 있거나 너무 깁니다")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise LinkError("http 또는 https 링크만 읽을 수 있습니다")
    if parts.username or parts.password:
        raise LinkError("아이디·비밀번호가 들어 있는 링크는 읽지 않습니다")
    host = parts.hostname
    if not host:
        raise LinkError("링크에 사이트 주소가 없습니다")
    try:
        port = parts.port
    except ValueError:
        raise LinkError("링크의 포트 번호가 올바르지 않습니다")
    if port not in (None, 80, 443):
        raise LinkError("80·443 이외의 포트는 읽지 않습니다")
    try:
        addrs = {a[4][0] for a in resolver(host, port or (443 if parts.scheme == "https" else 80), proto=socket.IPPROTO_TCP)}
    except OSError:
        raise LinkError(f"사이트를 찾지 못했습니다: {host}")
    if not addrs or not all(_is_public(a) for a in addrs):
        raise LinkError("공개 인터넷 주소가 아니어서 읽지 않습니다 (사내·내부 주소는 막혀 있습니다)")
    return url


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title, self.parts, self.frames, self.imgs = "", [], [], []
        self._skip, self._in_title = 0, False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "title":
            self._in_title = True
        if tag in SKIP_TAGS and tag != "head":
            self._skip += 1
        if tag == "iframe" and a.get("src"):
            self.frames.append(a["src"])
        if tag == "img":
            src = a.get("src") or a.get("data-src") or a.get("data-original")
            if src and not src.startswith("data:"):
                self.imgs.append(src)
        if tag in BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in SKIP_TAGS and tag != "head" and self._skip:
            self._skip -= 1
        if tag in BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip:
            self.parts.append(data)

    @property
    def text(self) -> str:
        """One line per block, no blank lines: the readers take text, not layout."""
        return "\n".join(l for l in (" ".join(l.split()) for l in "".join(self.parts).split("\n")) if l)


def parse_html(html: str) -> dict:
    p = _Page()
    p.feed(html)
    p.close()
    return {"title": " ".join(p.title.split()), "text": p.text, "frames": p.frames, "images": p.imgs}


def _decode(raw: bytes, content_type: str) -> str:
    m = re.search(r"charset=([\w-]+)", content_type or "", re.I) or re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", raw[:3000], re.I)
    enc = (m.group(1).decode() if m and isinstance(m.group(1), bytes) else m.group(1)) if m else "utf-8"
    for e in (enc, "utf-8", "cp949"):  # Korean sites still serve EUC-KR
        try:
            return raw.decode(e)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", "replace")


def _get(client: httpx.Client, url: str, *, referer: str = "", limit: int, resolver) -> tuple[bytes, str, str]:
    """-> (bytes, content-type, final url), asking once more if the site only stumbled."""
    try:
        return _get_once(client, url, referer=referer, limit=limit, resolver=resolver)
    except _Transient:
        time.sleep(RETRY_DELAY_S)
        return _get_once(client, url, referer=referer, limit=limit, resolver=resolver)


def _get_once(client: httpx.Client, url: str, *, referer: str = "", limit: int, resolver) -> tuple[bytes, str, str]:
    """-> (bytes, content-type, final url). Every hop is checked; the body is cut off at `limit` (too big is an error, not a silent cut)."""
    cur = url
    for _ in range(MAX_REDIRECTS + 1):
        cur = check_url(cur, resolver)
        headers = {"User-Agent": UA, "Accept": "*/*", **({"Referer": referer} if referer else {})}
        try:
            with client.stream("GET", cur, headers=headers, follow_redirects=False, timeout=TIMEOUT_S) as r:
                if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                    cur = urljoin(cur, r.headers["location"])
                    continue
                if r.status_code == 429 or r.status_code >= 500:
                    raise _Transient(f"사이트가 {r.status_code}로 응답했습니다 (일시적인 오류일 수 있습니다)")
                if r.status_code != 200:
                    raise LinkError(f"사이트가 {r.status_code}로 응답했습니다 (로그인이 필요하거나 막힌 페이지일 수 있습니다)")
                buf = bytearray()
                for chunk in r.iter_bytes():
                    buf += chunk
                    if len(buf) > limit:
                        raise LinkError(f"내용이 너무 큽니다 (한도 {limit // 1024 // 1024}MB)")
                return bytes(buf), r.headers.get("content-type", ""), cur
        except httpx.TimeoutException:
            raise _Transient("사이트가 제때 응답하지 않았습니다")
        except httpx.HTTPError as e:
            raise _Transient(f"사이트에 연결하지 못했습니다 ({type(e).__name__})")
    raise LinkError("이동(redirect)이 너무 많습니다")


def _images(client, urls: list[str], base: str, referer: str, resolver, failed: list) -> list[dict]:
    """The pictures worth reading: big enough to be a posting, real pictures (by their own bytes), not logos or icons."""
    from .extract import image_type
    out, seen = [], set()
    for u in urls:
        full = urljoin(base, u)
        if full in seen or SKIP_IMAGE.search(urlsplit(full).path.rsplit("/", 1)[-1]):
            continue
        seen.add(full)
        if len(seen) > MAX_CANDIDATES or len(out) >= MAX_IMAGES:
            break
        try:
            data, ctype, final = _get(client, full, referer=referer, limit=MAX_IMAGE_BYTES, resolver=resolver)
        except LinkError as e:
            failed.append(str(e))
            continue  # one picture that cannot be had does not spoil the rest
        if len(data) >= MIN_IMAGE_BYTES and image_type(data):
            out.append({"filename": urlsplit(final).path.rsplit("/", 1)[-1] or "image", "data": data, "url": final})
    return out


def read(url: str, *, client: httpx.Client | None = None, resolver=socket.getaddrinfo) -> dict:
    """-> {"kind": "text"|"images", "title", "url", "text", "images": [{"filename","data","url"}], "frames": n}. Raises LinkError."""
    own = client is None
    client = client or httpx.Client()
    try:
        raw, ctype, final = _get(client, url, limit=MAX_HTML_BYTES, resolver=resolver)
        if not re.search(r"html|xml|text", ctype, re.I):
            from .extract import image_type
            if image_type(raw):  # the link is a picture itself
                return {"kind": "images", "title": "", "url": final, "text": "", "images": [{"filename": urlsplit(final).path.rsplit("/", 1)[-1] or "image", "data": raw, "url": final}], "frames": 0}
            raise LinkError("글이나 이미지가 아닌 파일은 읽지 않습니다")
        page = parse_html(_decode(raw, ctype))
        host = urlsplit(final).hostname
        framed = []
        for src in page["frames"]:
            full = urljoin(final, src)
            if urlsplit(full).hostname != host or len(framed) >= MAX_FRAMES:  # ads and trackers live on other hosts
                continue
            try:
                fraw, fctype, ffinal = _get(client, full, referer=final, limit=MAX_HTML_BYTES, resolver=resolver)
            except LinkError:
                continue
            if re.search(r"html|text", fctype, re.I):
                framed.append((ffinal, parse_html(_decode(fraw, fctype))))
        if framed:  # the posting lives in the frame; the outer page is menus
            text = "\n\n".join(f["text"] for _, f in framed if f["text"]).strip()
            candidates = [(u, f["images"]) for u, f in framed]
        else:
            text, candidates = page["text"], [(final, page["images"])]
        text = text[:MAX_TEXT_CHARS]
        if len(text) >= MIN_TEXT_CHARS:
            return {"kind": "text", "title": page["title"], "url": final, "text": text, "images": [], "frames": len(framed)}
        images, failed = [], []
        for base, urls in candidates:
            images += _images(client, urls, base, final, resolver, failed)
        images = images[:MAX_IMAGES]
        if images:
            return {"kind": "images", "title": page["title"], "url": final, "text": text, "images": images, "frames": len(framed)}
        if failed:  # a posting that is a picture which could not be had is not "a short page": reading its few words would produce nonsense
            raise LinkError(f"공고 이미지를 받지 못했습니다 — {failed[0]} 잠시 뒤 다시 시도하거나, 이미지를 저장해서 올려 주세요")
        if text:
            return {"kind": "text", "title": page["title"], "url": final, "text": text, "images": [], "frames": len(framed)}
        raise LinkError("읽을 내용을 찾지 못했습니다 (로그인이 필요하거나, 글·이미지가 스크립트로 나중에 불러와지는 페이지일 수 있습니다)")
    finally:
        if own:
            client.close()
