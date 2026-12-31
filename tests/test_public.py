"""The public pages: closed until the owner has finished them, and honest about what is on sale."""
import re

import pytest

pytest.importorskip("flask")

from web import details, plans, public  # noqa: E402
from test_web import pytestmark, site  # noqa: E402,F401

ALL = list(public.PAGES)


def finish(monkeypatch):
    for k in details.ASK:
        monkeypatch.setattr(details, k, "help@studio.example" if k == "EMAIL" else f"Given {k}")
    monkeypatch.setattr(plans, "PROPOSED", False)
    monkeypatch.setattr(public, "find_spec", lambda name: True)


def test_unfinished_pages_are_for_the_owner_only(site, monkeypatch):
    finish(monkeypatch)
    guest, _ = site.guest()
    for gap in ("a detail", "a price", "the check"):
        with monkeypatch.context() as m:
            if gap == "a detail":
                m.setattr(details, "LAW", " ")
            elif gap == "a price":
                m.setattr(plans, "PROPOSED", True)
            else:
                m.setattr(public, "find_spec", lambda name: None)
            shut = ALL if gap == "a detail" else [x for x in ALL if public.PAGES[x] not in public.LEGAL]
            for path in ALL:
                if path not in shut:
                    assert site.app.test_client().get(path).status_code == 200
                    continue
                for c in (site.app.test_client(), guest):
                    r = c.get(path)
                    assert r.status_code == 302 and r.headers["Location"] == "/login"
                r = site.get(path)
                assert "Only you can see this page" in r.get_data(as_text=True)
                assert r.headers["X-Robots-Tag"] == "noindex"
            assert "Find the wrong line" not in site.app.test_client().get("/").get_data(as_text=True)


def test_finished_pages_are_public(site, monkeypatch):
    finish(monkeypatch)
    c = site.app.test_client()
    for path in ("/", *ALL):
        r = c.get(path)
        t = r.get_data(as_text=True)
        assert r.status_code == 200 and "Only you can see" not in t and "<mark>[" not in t
        assert r.headers["X-Robots-Tag"] == "all" and "Set-Cookie" not in r.headers
        assert "script-src" not in r.headers["Content-Security-Policy"] and "<script" not in t
        for link in set(re.findall(r'href="(/[a-z-]*)"', t)) - {"/login", "/signup"}:
            assert c.get(link).status_code == 200, link
    assert "Find the wrong line" not in site.get("/").get_data(as_text=True)       # signed in, "/" is still the studio
    assert c.get("/setup").headers["X-Robots-Tag"] == "noindex"


def test_prices_and_sign_up_come_from_the_plans(site, monkeypatch):
    finish(monkeypatch)
    c = site.app.test_client()
    monkeypatch.setitem(plans.PLANS["studio"], "price", 1234)
    monkeypatch.setattr(plans, "signups_open", lambda: True)
    t = c.get("/pricing").get_data(as_text=True)
    assert "$1,234" in t and "/signup?plan=studio" in t and 'href="/signup"' in t
    monkeypatch.setattr(plans, "signups_open", lambda: False)
    for path in ("/", *ALL):
        t = c.get(path).get_data(as_text=True)
        assert "/signup" not in t
    assert "Sign-up is not open yet" in c.get("/pricing").get_data(as_text=True)


def test_sign_up_waits_for_the_terms(site, monkeypatch):
    finish(monkeypatch)
    monkeypatch.setenv("SIGNUPS", "open")
    monkeypatch.setattr(plans.mail, "ready", lambda: True)
    assert plans.signups_open()
    for k in details.ASK:
        with monkeypatch.context() as m:
            m.setattr(details, k, "")
            assert not plans.signups_open(), k


def test_details_are_escaped(site, monkeypatch):
    finish(monkeypatch)
    monkeypatch.setattr(details, "NAME", "<b>A & B</b>")
    assert "<b>A" not in site.app.test_client().get("/terms").get_data(as_text=True)
