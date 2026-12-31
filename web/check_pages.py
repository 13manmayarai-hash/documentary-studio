"""The pages and requests of Script Check. Who is asking, and whether a request came from this site, is decided in site.py."""
import base64
import mimetypes

from flask import Blueprint, Response, redirect, request

from studio import check
from studio.core import StudioError
from studio.schema import US

from . import accounts, checks, link, plans, runner, site

pages = Blueprint("checks", __name__)
MAX_FILE = 3_000_000        # it travels in one request


def _own(p):
    u, st = site.user(), site.studio()
    if not checks.mine(st, u, p):
        raise site.Status(404, "There is no such script")
    return u, st


def _file(b):
    try:
        raw = base64.b64decode(b["data"], validate=True)
    except (KeyError, TypeError, ValueError):
        raise StudioError("The file did not arrive. Try again") from None
    if len(raw) > MAX_FILE:
        raise StudioError("Files here can be up to 3 MB")
    return raw


@pages.get("/checks")
def page():
    u = accounts.who(site.studio(), request.cookies.get(site.COOKIE)) if site.database_url() else None
    return site.html("checks.html", {"email": u["email"], "words": check.MAX_WORDS}) if u else redirect("/")


@pages.route("/api/checks", methods=["GET", "POST"])
def all_checks():
    u, st = site.user(), site.studio()
    if request.method == "GET":
        return site.reply({"checks": checks.listing(st, u), "connected": link.connected(st, u["id"]), "url": site.here() + "/mcp"})
    site.same_site()
    b = request.get_json()
    return site.reply({"id": checks.create(st, u, b.get("title"), b.get("body"))})


@pages.post("/api/checks/read")
def read():
    """The text of a Word file, for the person to look over before anything is saved."""
    site.user()
    site.same_site()
    return site.reply({"text": check.read_docx(_file(request.get_json()))})


@pages.get("/api/checks/<p>")
def one(p):
    _, st = _own(p)
    return site.reply(checks.view(st, p))


@pages.get("/api/checks/<p>/report")
def report(p):
    _, st = _own(p)
    name, body = check.report(st, p)
    return Response(body, content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@pages.post("/api/checks/<p>/<what>")
def change(p, what):
    u, st = _own(p)
    site.same_site()
    b = request.get_json()
    if what == "script":
        plans.room(st, u["id"], len(str(b.get("body") or "").encode()))
        return site.reply(check.revise(st, p, b.get("body")))
    if what == "reply":
        check.reply(st, p, b.get("line_id"), b.get("text"))
        return site.reply({"ok": True})
    if what == "delete":
        return site.reply(checks.delete(st, p, b.get("title")))
    if what == "stop":
        return site.reply(runner.stop(st, p))
    if what == "source":
        raw, name = _file(b), str(b.get("name") or "")[:200]
        plans.room(st, u["id"], len(raw))
        with st.tx():
            s = st.add(p, "source", {k: b.get(k) for k in ("title", "author", "document_date", "source_type") if b.get(k)}, US)
            s = st._store(p, s["id"], US, "IMPORT", None, None, raw, mimetypes.guess_type(name)[0] or "", name)
            if not s["characters"]:
                raise StudioError("No text could be read from this file. A scan needs a text layer first")
        return site.reply({"id": s["id"], "characters": s["characters"]})
    raise site.Status(404, "Not found")
