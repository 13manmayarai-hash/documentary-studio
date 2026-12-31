"""The pages anyone can read before signing in. They hold no script and set no cookie.

Until the owner has given every detail in details.py, the prices in plans.py are approved and Script Check exists, only the owner can open them:
a visitor gets the sign-in page instead, so an unfinished page is never public."""
from importlib.util import find_spec

from flask import Response, redirect, render_template, request
from markupsafe import Markup

from studio import export

from . import details, plans

PAGES = {"/home": "home", "/pricing": "pricing", "/start-here": "guide", "/privacy": "privacy", "/terms": "terms"}

LEGAL = ("privacy", "terms")


def waiting():
    """What the owner still has to give before visitors may see these pages."""
    return (details.missing() + (["approved prices"] if plans.PROPOSED else [])
            + ([] if find_spec("web.checks") else ["the Script Check feature"]))


def closed(name):
    """The terms and privacy policy open with the details alone, because sign-up asks people to accept them."""
    return bool(details.missing() if name in LEGAL else waiting())


def launched():
    return not waiting()


def money(p):
    return f"${p['price']:,}"


def give(key):
    """One of the owner's facts, or a marked gap where it is still missing."""
    return getattr(details, key).strip() or Markup("<mark>[{}]</mark>").format(details.ASK[key])


def mail():
    return Markup('<a href="mailto:{0}">{0}</a>').format(details.EMAIL) if details.EMAIL.strip() else give("EMAIL")


def join(plan, label, second=False):
    if not plans.signups_open():
        return Markup('<span class="dim">Sign-up is not open yet</span>')
    return Markup('<a class="go{}" href="/signup{}">{}</a>').format(
        " second" if second else "", "" if plan == "free" else f"?plan={plan}", label)


def show(name):
    text = render_template(f"{name}.html", page=name, fonts=export.font_css(linked=True), plans=plans.PLANS, money=money,
                           open=plans.signups_open(), give=give, mail=mail, join=join, waiting=waiting() if closed(name) else [],
                           connector=f"{request.host_url}mcp")
    r = Response(text, content_type="text/html; charset=utf-8")
    r.headers["Content-Security-Policy"] = ("default-src 'none'; style-src 'unsafe-inline'; font-src 'self'; img-src data:; "
                                            "form-action 'none'; base-uri 'none'; frame-ancestors 'none'")
    if not closed(name):
        r.headers["X-Robots-Tag"] = "all"
    return r


def add_to(app, viewer):
    def make(name):
        def page():
            if closed(name):
                u = viewer()
                if not (u and u["is_admin"]):
                    return redirect("/login")
            return show(name)
        return page
    for path, name in PAGES.items():
        app.add_url_rule(path, f"public_{name}", make(name))
