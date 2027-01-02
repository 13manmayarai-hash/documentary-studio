"""The hosted site. Every request passes three checks here: who is asking, whether this film is theirs, and whether
the request came from this site's own page."""
import gzip
import hashlib
import json
import os
import re
import secrets
import sys
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, Response, g, redirect, request

from studio import export, fetch, papers
from studio.core import StudioError
from studio.schema import US
from studio.server import boot, route

from . import accounts, billing, link, mail, plans, public, runner, tools
from .store import WebStudio, database_url

fetch.TIMEOUT, fetch.TRIES = 20, 2          # a hosted function has a time limit
PART = 3_500_000                            # hosted functions take and return at most 4.5 MB at a time
MAX_FILE = 40 * 1024 * 1024
COOKIE = "studio_login"
ACTIONS = ("record", "fetch", "source", "attest", "gate", "change", "script", "doc", "brief")

app = Flask(__name__, static_folder=None, template_folder="pages")
app.config["MAX_CONTENT_LENGTH"] = 4_400_000


class Status(Exception):
    def __init__(self, code, text):
        self.code, self.text = code, text


def studio():
    if "st" not in g:
        g.st = WebStudio()
    return g.st


@app.teardown_appcontext
def close(_):
    st = g.pop("st", None)
    if st:
        st.close()


def reply(body, code=200):
    raw = json.dumps(body, ensure_ascii=False, default=str).encode()
    r = Response(raw, code, content_type="application/json; charset=utf-8")
    if len(raw) > 2000 and "gzip" in request.headers.get("Accept-Encoding", ""):
        r.set_data(gzip.compress(raw, 6))
        r.headers["Content-Encoding"] = "gzip"
    if len(r.get_data()) > 4_400_000:
        raise Status(413, "This is too large to show here. Download the package instead")
    return r


@app.after_request
def headers(r):
    r.headers.setdefault("Cache-Control", "no-store")
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["X-Frame-Options"] = "DENY"
    r.headers["Referrer-Policy"] = "no-referrer"
    r.headers.setdefault("X-Robots-Tag", "noindex")
    if secure():
        r.headers["Strict-Transport-Security"] = "max-age=31536000"
    r.headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
    return r


@app.errorhandler(Exception)
def problem(e):
    code = getattr(e, "code", None)
    if isinstance(e, Status):
        return reply({"error": e.text}, e.code)
    if isinstance(e, StudioError):
        return reply({"error": str(e)}, 400)
    if isinstance(e, (ValueError, KeyError, TypeError, IndexError, AttributeError)):
        return reply({"error": f"Bad request: {e}"}, 400)
    if isinstance(code, int) and 400 <= code < 500:
        return reply({"error": "That file is too large" if code == 413 else "Not found"}, code)
    print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
    return reply({"error": "Something went wrong. Details are in the site's log"}, 500)


def secure():
    return bool(os.environ.get("VERCEL")) or request.is_secure


def visitor():
    # Vercel sets this header itself. Elsewhere anyone could, so the connection's own address counts.
    return (request.headers.get("X-Real-Ip") if os.environ.get("VERCEL") else None) or request.remote_addr or "unknown"


def same_site():
    """Only this site's own pages may change anything. Another site cannot add the header or fake the origin."""
    origin = request.headers.get("Origin")
    if request.headers.get("X-Studio-Token") != "web" or (origin and urlsplit(origin).netloc != request.host):
        raise Status(403, "This request did not come from the studio's own page")


def user():
    u = accounts.who(studio(), request.cookies.get(COOKIE))
    if not u:
        raise Status(401, "Sign in first")
    return u


def html(name, start):
    nonce = secrets.token_urlsafe(16)
    text = export.page(start, linked=True) if name == "app" else (Path(__file__).parent / name).read_text("utf-8").replace(
        "/*FONTS*/", export.font_css(linked=True)).replace("/*BOOT*/null", json.dumps(start).replace("<", "\\u003c"))
    r = Response(text.replace("<script>", f'<script nonce="{nonce}">', 1), content_type="text/html; charset=utf-8")
    r.headers["Content-Security-Policy"] = (
        f"default-src 'none'; script-src 'nonce-{nonce}'{f' {request.host}/recorder.js' if name == 'app' else ''}; "
        "style-src 'unsafe-inline'; connect-src 'self'; img-src data:; media-src blob:; font-src 'self'; "
        "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
    return r


def signed_in(token):
    r = reply({"ok": True})
    r.set_cookie(COOKIE, token, max_age=accounts.LOGIN_DAYS * 86400, httponly=True, secure=secure(), samesite="Lax")
    return r


# ---------- pages and accounts

@app.get("/")
def home():
    if not database_url():
        return html("login.html", {"mode": "no_database"})
    u = accounts.who(studio(), request.cookies.get(COOKIE))
    if not u:
        owner = studio().one("SELECT 1 AS x FROM users WHERE is_admin=1 AND password IS NOT NULL")
        if owner and public.launched():
            return public.show("home")
        return html("login.html", sign_in() if owner else {"mode": "setup"})
    return html("app", {"token": "web", "web": {"email": u["email"], "admin": bool(u["is_admin"]), "part": PART,
                                                "agents": bool(os.environ.get("ANTHROPIC_API_KEY")) and plans.house(u)}, **boot()})


public.add_to(app, lambda: accounts.who(studio(), request.cookies.get(COOKIE)))


@app.get("/fonts/<name>.woff2")
def font(name):
    files = {f.stem: f for f in export.FONTS.glob("*.woff2")}       # only what is there, whatever the name says
    if name not in files:
        raise Status(404, "Not found")
    return Response(files[name].read_bytes(), content_type="font/woff2",
                    headers={"Cache-Control": "public, max-age=2592000"})


@app.get("/recorder.js")
def recorder():
    return Response(export.RECORDER.read_bytes(), content_type="text/javascript; charset=utf-8",
                    headers={"Cache-Control": "public, max-age=3600"})


def sign_in(**more):
    return {"mode": "login", "signup": plans.signups_open(), "mail": mail.ready(), **more}


@app.get("/login")
def login_page():
    if not database_url() or accounts.who(studio(), request.cookies.get(COOKIE)):
        return redirect("/")
    return html("login.html", sign_in())


@app.get("/signup")
def signup_page():
    if database_url() and accounts.who(studio(), request.cookies.get(COOKIE)):
        return redirect("/account")
    p = plans.PLANS.get(request.args.get("plan"))
    return html("login.html", {"mode": "signup" if plans.signups_open() else "closed", "plan": p and p["price"] and {
        "id": request.args["plan"], **p}})


@app.get("/forgot")
def forgot_page():
    return html("login.html", {"mode": "forgot" if mail.ready() else "no_mail"})


@app.get("/start")
def start_page():
    p = request.args.get("plan")
    return html("login.html", {"mode": "start", "plan": p if p in plans.PLANS else None})


@app.get("/reset")
def reset_page():
    return html("login.html", {"mode": "reset"})


@app.get("/account")
def account_page():
    u = accounts.who(studio(), request.cookies.get(COOKIE)) if database_url() else None
    if not u:
        return redirect("/login")
    return html("account.html", {"email": u["email"], "admin": bool(u["is_admin"]), "plans": plans.PLANS,
                                 "proposed": plans.PROPOSED, "payments": billing.mode(), "mail": mail.ready(),
                                 "signups": plans.signups_open()})


@app.get("/join")
def join_page():
    return html("login.html", {"mode": "join"})         # the key stays after the # and never reaches a log


@app.get("/setup")
def setup_page():
    return html("login.html", {"mode": "setup"})


@app.post("/auth/<what>")
def auth(what):
    same_site()
    st, b = studio(), request.get_json()
    if what == "login":
        return signed_in(accounts.login(st, b.get("email"), b.get("password"), visitor()))
    if what == "setup":
        return signed_in(accounts.setup(st, b.get("code"), b.get("email"), b.get("password") or "", visitor()))
    if what == "join":
        accounts.limit(st, f"join:{visitor()}")
        return signed_in(accounts.join(st, b.get("token"), b.get("password") or ""))
    if what == "signup":
        accounts.sign_up(st, b.get("email"), b.get("terms"), visitor(), address(), b.get("plan"))
        return reply({"ok": True})
    if what == "forgot":
        accounts.forgot(st, b.get("email"), visitor(), address())
        return reply({"ok": True})
    if what == "logout":
        accounts.logout(st, request.cookies.get(COOKIE) or "")
        r = reply({"ok": True})
        r.delete_cookie(COOKIE)
        return r
    raise Status(404, "Not found")


@app.route("/api/people", methods=["GET", "POST"])
@app.post("/api/people/<uid>/remove")
def people(uid=None):
    u, st = user(), studio()
    if not u["is_admin"]:
        raise Status(403, "Only the owner manages people")
    if request.method == "GET":
        return reply(accounts.members(st))
    same_site()
    if uid:
        return reply(accounts.remove(st, uid))
    return reply({"link": f"{request.host_url}join#{accounts.make_link(st, request.get_json().get('email'))}"})


from . import check_pages  # noqa: E402  the pages for Script Check use what is defined above

app.register_blueprint(check_pages.pages)


def address():
    """For links in emails and for coming back from a payment. Never from the request where the site knows its own address:
    otherwise a forged Host header could send someone's password link to another site."""
    try:
        return runner.site_url()
    except StudioError:
        return here()


# ---------- plan, payment, and leaving

@app.get("/api/account")
def account():
    u, st = user(), studio()
    paid = bool((request.args.get("fresh") or request.args.get("paid")) and
                billing.refresh(st, u["id"], request.args.get("paid")))
    return reply({**plans.summary(st, u["id"]), "paid": paid})


@app.post("/api/account/<what>")
def account_do(what):
    same_site()
    u, st, b = user(), studio(), request.get_json()
    if what == "checkout":
        return reply(billing.checkout(st, u["id"], b.get("plan"), address()))
    if what == "payment":
        return reply(billing.portal(st, u["id"], address()))
    if what == "delete":
        r = reply(accounts.delete_account(st, u, b.get("password"), visitor()))
        r.delete_cookie(COOKIE)
        return r
    raise Status(404, "Not found")


@app.post("/stripe/webhook")
def stripe_event():
    billing.event(studio(), request.get_data(), request.headers.get("Stripe-Signature"))
    return reply({"ok": True})


# ---------- films

def allowed(u, limit):
    """The owner pays, so only the owner goes above the standard limit."""
    if not u["is_admin"] and float(limit) > runner.STANDARD:
        raise Status(403, f"Only the site's owner can set a limit above ${runner.STANDARD}")
    return limit


def mine(u, p):
    """Your own films. The owner also opens those of the people they invited, but never a customer's."""
    f = studio().one("SELECT f.user_id,u.origin FROM films f JOIN users u ON u.id=f.user_id WHERE f.project=?", p)
    if not f or not (f["user_id"] == u["id"] or (u["is_admin"] and f["origin"] == "invited")):
        raise Status(404, "There is no such film")


@app.route("/api/projects", methods=["GET", "POST"])
def films():
    u, st = user(), studio()
    if request.method == "GET":
        return reply(st.q("SELECT p.slug,p.title FROM projects p JOIN films f ON f.project=p.slug JOIN users u ON "
                          "u.id=f.user_id WHERE f.user_id=? OR (?=1 AND u.origin='invited') ORDER BY p.created_at", u["id"], u["is_admin"]))
    same_site()
    b = {k: v for k, v in request.get_json().items() if k not in ("slug", "role")}
    limit = allowed(u, b.pop("limit", None) or runner.STANDARD)
    out = link.new_film(st, u, b, limit)
    return reply(out)


@app.route("/api/projects/<p>", methods=["GET"], defaults={"rest": ""})
@app.route("/api/projects/<p>/<path:rest>", methods=["GET", "POST"])
def film(p, rest):
    u, st, get = user(), studio(), request.method == "GET"
    mine(u, p)
    if not get:
        same_site()
    path = [x for x in rest.split("/") if x]
    if get:
        if not path:
            return reply(export.view(st.mirror(p), p))
        if path == ["agents"]:
            return reply(runner.status(st, p))
        if path[0] == "part":
            return take_part(st, u, p, path[1], int(path[2]))
        if path[0] in ("text", "script"):
            return reply(route(st, True, ["projects", p, *path], {}, {}))
        raise Status(404, "Not found")
    if path[0] == "part":
        n = int(path[2])
        if not re.fullmatch(r"[0-9a-zA-Z-]{8,64}", path[1]) or not 0 <= n < MAX_FILE // PART + 1:
            raise StudioError("That file is too large")
        clean(st)
        plans.room(st, u["id"], len(request.get_data()))
        st.con.execute("INSERT INTO parts(upload,part,body) VALUES(?,?,?) ON CONFLICT (upload,part) DO UPDATE SET "
                       "body=excluded.body", (key(u, p, path[1]), n, request.get_data()))
        return reply({"ok": True})
    b = request.get_json()
    if not isinstance(b, dict):
        raise StudioError("Expected a JSON object")
    if path == ["delete"]:
        return reply(accounts.delete_film(st, u, p, b.get("title")))
    if path[0] == "agents" and path != ["agents", "stop"] and not plans.house(u):
        raise Status(403, "Your films run in your own Claude. Connect it from the menu")
    if path == ["agents", "start"]:
        return reply(runner.start(st, p, b.get("role") or "", b.get("note")))
    if path == ["agents", "stop"]:
        return reply(runner.stop(st, p))
    if path == ["agents", "limit"]:
        return reply(runner.set_limit(st, p, allowed(u, b.get("limit"))))
    if path == ["download"]:
        return reply(prepare_download(st, u, p, b.get("source"), b.get("paper")))
    if path[0] not in ACTIONS:
        raise Status(404, "Not found")
    if path[0] != "source":             # an upload was already counted, part by part
        plans.room(st, u["id"])
    if path[0] == "source":
        up, count = key(u, p, str(b["upload"])), int(b["parts"])
        rows = st.q("SELECT body FROM parts WHERE upload=? ORDER BY part", up)
        if not rows or len(rows) != count:
            raise StudioError("The upload was interrupted. Try again")
        b = {"raw": b"".join(bytes(r["body"]) for r in rows)}
        st.con.execute("DELETE FROM parts WHERE upload=?", (up,))
        if len(b["raw"]) > MAX_FILE:
            raise StudioError("Files can be up to 40 MB")
    return reply(route(st, False, ["projects", p, *path], b, request.args.to_dict()))


# ---------- large files travel in parts

def key(u, p, name):
    return f"{u['id']}:{p}:{name}"


def clean(st):
    st.con.execute("DELETE FROM parts WHERE created_at < now() - interval '2 hours'")


def prepare_download(st, u, p, source, paper=None):
    if paper:
        name, body = papers.paper(st, p, paper)
    elif source:
        d = st.document(p, st.get(p, "source", source)["id"])
        if not d:
            raise StudioError("There is no saved copy")
        name, body = d["file"].rsplit("/", 1)[-1], st.read_file(p, d["file"])
    else:
        name, body = f"{p}.zip", export.package(st.mirror(p), p)
    clean(st)
    ref = f"get-{secrets.token_hex(16)}"
    st.con.execute("DELETE FROM parts WHERE starts_with(upload,?)", (key(u, p, "get-"),))    # one download at a time
    parts = range(0, max(len(body), 1), PART)
    with st.tx():
        for n, at in enumerate(parts):
            st.con.execute("INSERT INTO parts(upload,part,body) VALUES(?,?,?)", (key(u, p, ref), n, body[at:at + PART]))
    return {"id": ref, "parts": len(parts), "name": name, "sha256": hashlib.sha256(body).hexdigest()}


def take_part(st, u, p, ref, n):
    r = st.one("SELECT body FROM parts WHERE upload=? AND part=?", key(u, p, ref), n)
    if not r:
        raise Status(404, "That download has expired. Start it again")
    return Response(bytes(r["body"]), content_type="application/octet-stream",
                    headers={"Content-Disposition": "attachment"})


# ---------- the agents' endpoint

def here():
    """This site's own address, as the visitor sees it."""
    return f"{'https' if secure() else 'http'}://{request.host}"


@app.route("/mcp", methods=["GET", "POST", "DELETE"])
def mcp():
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    st, token = studio(), token.strip() if scheme.lower() == "bearer" else ""
    run = runner.by_token(st, token)
    run = None if run and run["linked"] else run            # a job key is no sign-in
    u = None if run else link.who(st, token)
    if not run and not u:
        r = reply({"error": "Sign in first, or this key's run has ended"}, 401)
        r.headers["WWW-Authenticate"] = f'Bearer resource_metadata="{here()}/.well-known/oauth-protected-resource"'
        return r
    if request.method != "POST":
        return reply({"error": "Use POST"}, 405)
    asked = request.headers.get("MCP-Protocol-Version")
    if asked and asked not in tools.VERSIONS:      # the protocol says to refuse a version the server does not speak
        return reply({"jsonrpc": "2.0", "id": None, "error": {
            "code": -32600, "message": f"Unsupported MCP-Protocol-Version {asked}. Supported: {', '.join(tools.VERSIONS)}"}}, 400)
    if run:
        way = (lambda: tools.catalogue(run), lambda n, a: tools.call(st, run, n, a))
    else:
        way = (link.catalogue, lambda n, a: link.call(st, u, n, a, here()), link.HELP)
    msg = request.get_json(silent=True)
    if isinstance(msg, list):
        out = [x for x in (tools.handle(m, *way) for m in msg[:50]) if x] or None
    else:
        out = tools.handle(msg, *way)
    return reply(out) if out else Response(status=202)


# ---------- signing in from Claude (OAuth 2.1 with PKCE)

@app.get("/.well-known/oauth-protected-resource")
@app.get("/.well-known/oauth-protected-resource/mcp")
def resource():
    return reply({"resource": here() + "/mcp", "authorization_servers": [here()], "bearer_methods_supported": ["header"]})


@app.get("/.well-known/oauth-authorization-server")
@app.get("/.well-known/oauth-authorization-server/mcp")
def server():
    return reply({"issuer": here(), "authorization_endpoint": here() + "/authorize", "token_endpoint": here() + "/token",
                  "registration_endpoint": here() + "/register", "response_types_supported": ["code"],
                  "grant_types_supported": ["authorization_code", "refresh_token"],
                  "code_challenge_methods_supported": ["S256"], "token_endpoint_auth_methods_supported": ["none"]})


@app.errorhandler(link.OAuthError)
def oauth_problem(e):
    return reply({"error": e.code, "error_description": e.text}, 400)


@app.post("/register")
def register():
    return reply(link.register(studio(), request.get_json()), 201)


@app.post("/token")
def token():
    return reply(link.token(studio(), request.form))


@app.route("/authorize", methods=["GET", "POST"])
def authorize():
    if request.method == "POST":
        same_site()
        u, b = user(), request.get_json()
        return reply({"to": link.allow(studio(), u["id"], b["request"]) if b.get("allow") is True
                      else link.deny(studio(), b["request"])})
    q = request.args.to_dict()
    try:
        link.check_request(studio(), q)
    except (StudioError, ValueError) as e:
        return html("login.html", {"mode": "bad_request", "why": str(e)})
    u = accounts.who(studio(), request.cookies.get(COOKIE))
    return html("login.html", {"mode": "allow", "email": u["email"], "request": q, "app": link.app_name(q["redirect_uri"])} if u else sign_in(again=True))


@app.route("/api/connection", methods=["GET", "POST"])
def connection():
    u = user()
    if request.method == "POST":
        same_site()
        return reply(link.disconnect(studio(), u["id"]))
    return reply({"connected": link.connected(studio(), u["id"]), "url": here() + "/mcp"})
