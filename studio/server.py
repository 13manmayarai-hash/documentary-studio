"""Local web interface. It acts as the user, so it listens on this computer only and needs a session token."""
import json
import mimetypes
import secrets
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from . import export, papers
from .core import Studio, StudioError
from .schema import DOCS, KINDS, US

MAX_BODY = 60 * 1024 * 1024


def boot():
    """What the page needs to know about record types."""
    return {"docs": list(DOCS), "kinds": {k: {"fields": {
        n: {"type": f.type, "enum": f.enum, "required": f.required, "ref": f.ref}
        for n, f in d.fields.items() if not f.computed}} for k, d in KINDS.items()}}


class Download:
    def __init__(self, name, body):
        self.name, self.body = name, body


def route(st, get, path, b, query):
    """One request from the interface. The caller has already decided that it comes from the user."""
    if path == ["projects"]:
        return st.projects() if get else st.create_project(US, **b)
    p, rest = path[1], path[2:]
    st.project(p)
    if get:
        if not rest:
            return export.view(st, p)
        if rest[0] == "text":
            d = st.document(p, rest[1])
            return {"text": d["text"] if d else ""}
        if rest[0] == "original":      # always a download: a saved page must never run here
            d = st.document(p, rest[1])
            if not d:
                raise StudioError("There is no saved copy")
            return Download(d["file"].rsplit("/", 1)[-1], st.read_file(p, d["file"]))
        if rest[0] == "paper":
            return Download(*papers.paper(st, p, rest[1]))
        if rest[0] == "script":
            return st.script(p, int(rest[1])) or {}
        raise StudioError("Not found")
    act = rest[0]
    if act == "record":
        kind = rest[1]
        if len(rest) == 2:
            return st.add(p, kind, b, US)
        if rest[-1] == "withdraw":
            return st.withdraw(p, kind, rest[2], US, b.get("reason"))
        return st.update(p, kind, rest[2], b["fields"], US, b.get("reason"))
    if act == "fetch":
        return st.fetch_source(p, rest[1], US, bool(b.get("archive")))
    if act == "source":                # /source/SRC-001/upload?name=x.pdf
        return st._store(p, st.get(p, "source", rest[1])["id"], US, "IMPORT", None, None, b["raw"],
                         mimetypes.guess_type(query.get("name", ""))[0] or "", query.get("name", ""))
    if act == "attest":
        return st.attest(p, rest[1], US, b.get("reason"))
    if act == "gate":
        return st.decide_gate(p, rest[1], b["decision"], US, b.get("notes"), b.get("limitations"), b.get("angle"))
    if act == "change":
        return st.decide_change(p, rest[1], b["approve"] is True, US, b.get("note"))
    if act == "script":
        return st.put_script(p, b["body"], US, b.get("note"))
    if act == "doc":
        return st.put_doc(p, rest[1], b["content"], US)
    if act == "brief":
        return st.update_project(p, b, US)
    if act == "export":
        return export.export(st, p)
    raise StudioError("Not found")


def make(db, projects_dir, port, token=None):
    token = token or secrets.token_urlsafe(24)

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, body, ctype="application/json; charset=utf-8", extra=()):
            if not isinstance(body, bytes):
                body = (body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)).encode()
            self.send_response(code)
            for k, v in (("Content-Type", ctype), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                         ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY"),
                         ("Referrer-Policy", "no-referrer"), *extra):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def handle_any(self):
            n = self.server.server_address[1]
            if self.headers.get("Host") not in (f"127.0.0.1:{n}", f"localhost:{n}"):
                return self.send(403, {"error": "Open the interface at 127.0.0.1"})
            u = urlsplit(self.path)
            query = {k: v[0] for k, v in parse_qs(u.query).items()}
            given = self.headers.get("X-Studio-Token") or (query.get("key") if self.command == "GET" else None) or ""
            if not secrets.compare_digest(given.encode(), token.encode()):
                return self.send(403, "Open the link that 'studio serve' printed. It carries the session key.",
                                 "text/plain; charset=utf-8")
            st = Studio(db, projects_dir)
            try:
                parts = [unquote(x) for x in u.path.strip("/").split("/")]
                if self.command == "GET" and parts == [""]:
                    return self.send(200, export.page({"token": token, **boot()}),
                                     "text/html; charset=utf-8")
                if self.command == "GET" and parts == ["recorder.js"]:
                    return self.send(200, export.RECORDER.read_bytes(), "text/javascript; charset=utf-8")
                if parts[0] != "api":
                    return self.send(404, {"error": "Not found"})
                body = {}
                if self.command == "POST":
                    size = int(self.headers.get("Content-Length") or 0)
                    if size > MAX_BODY:
                        return self.send(413, {"error": "That file is too large"})
                    raw = self.rfile.read(size)
                    if parts[-1] != "upload":
                        body = json.loads(raw or b"{}")
                        if not isinstance(body, dict):
                            raise StudioError("Expected a JSON object")
                    else:
                        body = {"raw": raw}
                out = route(st, self.command == "GET", parts[1:], body, query)
                if isinstance(out, Download):
                    self.send(200, out.body, "application/octet-stream",
                              (("Content-Disposition", f'attachment; filename="{out.name}"'),))
                else:
                    self.send(200, out)
            except StudioError as e:
                self.send(400, {"error": str(e)})
            except (ValueError, KeyError, TypeError, IndexError) as e:
                self.send(400, {"error": f"Bad request: {e}"})
            except Exception as e:
                print(f"error: {e!r}", file=sys.stderr)
                self.send(500, {"error": "Something went wrong. Details are in the terminal"})
            finally:
                st.close()

        do_GET = do_POST = handle_any

    return ThreadingHTTPServer(("127.0.0.1", port), H), token


def serve(db, projects_dir, port):
    srv, token = make(db, projects_dir, port)
    print(f"Documentary Studio: http://127.0.0.1:{srv.server_address[1]}/?key={token}\nPress Ctrl+C to stop.", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
