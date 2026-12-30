"""Retrieve source documents and keep the original bytes next to the extracted text."""
import hashlib
import http.client
import io
import ipaddress
import json
import os
import re
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

MAX_BYTES = 40 * 1024 * 1024
TIMEOUT, TRIES, PDF_SECONDS = 40, 3, 90
UA = "Mozilla/5.0 (compatible; documentary-studio/2.0)"
ARCHIVE = "https://web.archive.org/web/2id_/"


class FetchError(Exception):
    pass


def canonical(url):
    """Same page, same key: ignore scheme, www, tracking parameters, fragment and trailing slash."""
    if not url:
        return None
    u = urllib.parse.urlsplit(url.strip())
    host = (u.hostname or "").removeprefix("www.")
    if u.port and u.port not in (80, 443):
        host += f":{u.port}"
    q = sorted((k, v) for k, v in urllib.parse.parse_qsl(u.query, keep_blank_values=True)
               if not re.match(r"utm_|fbclid$|gclid$|mc_[ce]id$", k))
    return host + (u.path.rstrip("/") or "/") + ("?" + urllib.parse.urlencode(q) if q else "")


def check_url(url):
    u = urllib.parse.urlsplit(url or "")
    if u.scheme not in ("http", "https") or not u.hostname:
        raise FetchError("Only http and https URLs can be retrieved")
    if os.environ.get("STUDIO_ALLOW_PRIVATE_HOSTS") == "1":
        return
    if u.hostname == "localhost" or u.hostname.endswith((".local", ".internal")):
        raise FetchError("Refusing to retrieve a private address")
    try:
        addrs = {i[4][0] for i in socket.getaddrinfo(u.hostname, None)}
    except OSError:
        return  # behind a proxy the name may resolve only there
    if any(not ipaddress.ip_address(a.split("%")[0]).is_global for a in addrs):
        raise FetchError("Refusing to retrieve a private address")


class _Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _connect(address, *a, **k):
    """Connect only to an address that was checked, so that a name cannot change its answer in between."""
    last = None
    for *_, sockaddr in socket.getaddrinfo(*address, type=socket.SOCK_STREAM):
        if not ipaddress.ip_address(sockaddr[0].split("%")[0]).is_global:
            raise FetchError("Refusing to retrieve a private address")
        try:
            return socket.create_connection(sockaddr[:2], *a, **k)
        except OSError as e:
            last = e
    raise last or OSError("no address")


def _opener():
    if os.environ.get("STUDIO_ALLOW_PRIVATE_HOSTS") == "1" or urllib.request.getproxies().keys() & {"http", "https"}:
        return urllib.request.build_opener(_Redirect)      # through a proxy, the proxy decides what is reachable

    def handler(base, cls, scheme):
        class Conn(cls):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                self._create_connection = _connect
        return type("Checked", (base,), {f"{scheme}_open": lambda self, req: self.do_open(Conn, req)})
    return urllib.request.build_opener(
        _Redirect, handler(urllib.request.HTTPHandler, http.client.HTTPConnection, "http"),
        handler(urllib.request.HTTPSHandler, http.client.HTTPSConnection, "https"))


def download(url, tries=None, wait=1.5):
    check_url(url)
    tries, opener = tries or TRIES, _opener()
    req = urllib.request.Request(urllib.parse.quote(url, safe="%/:=&?~#+!$,;'@()*[]"),
                                 headers={"User-Agent": UA, "Accept": "*/*"})
    for n in range(tries):
        try:
            with opener.open(req, timeout=TIMEOUT) as r:
                body = r.read(MAX_BYTES + 1)
                if len(body) > MAX_BYTES:
                    raise FetchError("Document is larger than 40 MB")
                return {"status": r.status, "final_url": r.url, "body": body,
                        "content_type": r.headers.get("Content-Type", "")}
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or n == tries - 1:
                raise FetchError(f"HTTP {e.code} {e.reason}") from None
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as e:
            if n == tries - 1:
                raise FetchError(f"Could not connect: {getattr(e, 'reason', e)}") from None
        time.sleep(wait * (n + 1))


class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "template", "svg"}
    INLINE = {"a", "abbr", "b", "bdi", "bdo", "cite", "code", "em", "font", "i", "mark", "q", "s", "small", "span",
              "strong", "sub", "sup", "time", "u", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip, self.in_title, self.meta = [], 0, False, {}

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag == "title":
            self.in_title = True
        elif tag == "meta":
            a = dict(attrs)
            key = (a.get("name") or a.get("property") or "").lower()
            if a.get("content") and re.search(r"author|publish|date|site_name|description", key):
                self.meta[key] = a["content"][:500]
        if tag not in self.INLINE:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag == "title":
            self.in_title = False
        if tag not in self.INLINE:
            self.out.append("\n")

    def handle_data(self, data):
        if self.in_title:
            self.meta["title"] = (self.meta.get("title", "") + data).strip()[:500]
        elif not self.skip:
            self.out.append(data)


def _pypdf(body):
    try:
        import pypdf
    except ImportError:
        return "pdf", "", {"note": "Install poppler (pdftotext) to read PDF text"}
    try:
        doc, pages, end = pypdf.PdfReader(io.BytesIO(body)), [], time.monotonic() + PDF_SECONDS
        for x in doc.pages:
            if time.monotonic() > end:
                break
            pages.append(x.extract_text() or "")
    except Exception as e:          # damaged and encrypted files raise many kinds of error
        return "pdf", "", {"note": f"This PDF could not be read: {type(e).__name__}"}
    text = "\f".join(pages)
    meta = {"pages": len(doc.pages)}
    if len(pages) < len(doc.pages):
        meta["note"] = f"Only the first {len(pages)} pages were read. Import the pages you need as a smaller file"
    return "pdf", text if text.strip() else "", meta


def extract(body, content_type, name=""):
    """Return (kind, text, metadata). Text is '' when the document has no readable text layer."""
    kind, text, meta = _extract(body, content_type, name)
    return kind, text.replace("\0", ""), json.loads(json.dumps(meta).replace("\\u0000", ""))


def _extract(body, content_type, name):
    ct, name = content_type.lower(), name.lower()
    if body[:5] == b"%PDF-" or "pdf" in ct:
        with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
            f.write(body)
            f.flush()
            try:
                r = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", f.name, "-"],
                                   capture_output=True, timeout=180)
            except FileNotFoundError:
                return _pypdf(body)
            except subprocess.TimeoutExpired:
                return "pdf", "", {"note": "PDF text extraction timed out"}
        text = r.stdout.decode("utf-8", "replace").removesuffix("\f")
        return "pdf", text if text.strip() else "", {"pages": text.count("\f") + 1}
    if b"\0" in body[:4000]:
        return "bin", "", {}
    m = re.search(r"charset=[\"']?([\w-]+)", ct) or re.search(rb"charset=[\"']?([\w-]+)", body[:3000])
    enc = m.group(1) if m else "utf-8"
    try:
        s = body.decode(enc if isinstance(enc, str) else enc.decode(), "replace")
    except LookupError:
        s = body.decode("utf-8", "replace")
    if "html" in ct or name.endswith((".html", ".htm")) or re.match(r"\s*(<!doctype html|<html)", s, re.I):
        p = _Text()
        p.feed(s)
        p.close()
        t = re.sub(r"[ \t\r\xa0]+", " ", "".join(p.out))
        return "html", re.sub(r"\s*\n\s*", "\n", t).strip(), p.meta
    if "json" in ct:
        try:
            s = json.dumps(json.loads(s), indent=1, ensure_ascii=False)
        except ValueError:
            pass
        return "json", s, {}
    return "txt", s, {}


def sha256(body):
    return hashlib.sha256(body).hexdigest()
