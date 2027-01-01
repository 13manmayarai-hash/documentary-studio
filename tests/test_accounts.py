"""Sign-up, plans, payments and leaving. Needs a PostgreSQL database that may be emptied, as in test_web.py. Stripe and the
mail server are stand-ins that the real client libraries talk to."""
import datetime as dt
import hashlib
import hmac
import http.server
import json
import os
import re
import socketserver
import threading
import time
from urllib.parse import parse_qsl, urlsplit

import pytest

from conftest import RD
from test_web import CODE, GUEST, H, OWNER, PW, Claude, site  # noqa: F401
from web import details

pytestmark = pytest.mark.skipif(not os.environ.get("STUDIO_TEST_PG"), reason="set STUDIO_TEST_PG to test the hosted site")
ANN, BOB, HOOK = "ann@example.com", "bob@example.com", "whsec_test"


class Mail(socketserver.StreamRequestHandler):
    box = []

    def handle(self):
        say = lambda t: self.wfile.write(t.encode() + b"\r\n")  # noqa: E731
        say("220 hi")
        while line := self.rfile.readline().decode().strip():
            word = line.split()[0].upper()
            if word == "DATA":
                say("354 go")
                text = b""
                while not text.endswith(b"\r\n.\r\n"):
                    text += self.rfile.readline()
                Mail.box.append((self.to, text.decode().replace("=\r\n", "").replace("=3D", "=")))
            if word == "RCPT":
                self.to = re.search("<(.*?)>", line).group(1)
            say("221 bye" if word == "QUIT" else "250 ok")
            if word == "QUIT":
                return


class Stripe(http.server.BaseHTTPRequestHandler):
    calls, sessions, subs, down = [], {}, {}, False

    def log_message(self, *a):
        pass

    def out(self, body, code=200):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.go({})

    def do_DELETE(self):
        self.go({})

    def do_POST(self):
        self.go(dict(parse_qsl(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode())))

    def go(self, b):
        u = urlsplit(self.path)
        path, q = u.path.removeprefix("/v1/"), dict(parse_qsl(u.query))
        Stripe.calls.append((self.command, path, b))
        if Stripe.down:
            return self.out({"error": {"type": "invalid_request_error", "message": "no"}}, 400)
        if self.command == "POST" and path == "customers":
            return self.out({"id": "cus_" + b["metadata[user_id]"], "object": "customer"})
        if self.command == "POST" and path == "checkout/sessions":
            id = f"cs_{len(Stripe.sessions) + 1}"
            Stripe.sessions[id] = {"id": id, "object": "checkout.session", "customer": b["customer"], "mode": b["mode"],
                                   "status": "open", "payment_status": "unpaid", "url": f"https://pay.example/{id}",
                                   "payment_intent": f"pi_{id}", "subscription": None}
            return self.out(Stripe.sessions[id])
        if path.endswith("/expire"):
            s = Stripe.sessions[path.split("/")[2]]
            s["status"] = "expired"
            return self.out(s)
        if path in ("checkout/sessions", "subscriptions"):
            rows = (Stripe.sessions if "sessions" in path else Stripe.subs).values()
            return self.out({"object": "list", "has_more": False, "url": "/v1/" + path, "data": [
                r for r in rows if r["customer"] == q["customer"] and q["status"] in ("all", r["status"])]})
        if path.startswith("checkout/sessions/"):
            return self.out(Stripe.sessions[path.split("/")[2]])
        if path.startswith("subscriptions/"):
            s = Stripe.subs[path.split("/")[1]]
            if self.command == "DELETE":
                s["status"] = "canceled"
            return self.out(s)
        self.out({"id": path.split("/")[-1] + "_1", "object": "x", "url": "https://pay.example/portal"})


def send_event(s, kind, obj, code=200, secret=HOOK):
    raw = json.dumps({"id": "evt_1", "object": "event", "type": kind, "data": {"object": obj}})
    t = int(time.time())
    sig = hmac.new(secret.encode(), f"{t}.{raw}".encode(), hashlib.sha256).hexdigest()
    r = s.app.test_client().post("/stripe/webhook", data=raw, headers={"Stripe-Signature": f"t={t},v1={sig}"})
    assert r.status_code == code, r.get_data(as_text=True)


def subscription(customer, status="active", id="sub_1", days=30, ends=False):
    now = int(time.time())
    Stripe.subs[id] = {"id": id, "object": "subscription", "customer": customer, "status": status,
                       "cancel_at_period_end": ends, "cancel_at": None, "items": {"object": "list", "data": [
                           {"id": "si_1", "object": "subscription_item", "current_period_start": now - 60 + (days - 30) * 86400,
                            "current_period_end": now + days * 86400}]}}
    return Stripe.subs[id]


@pytest.fixture
def shop(site, monkeypatch):  # noqa: F811
    Mail.box, Stripe.calls, Stripe.sessions, Stripe.subs, Stripe.down = [], [], {}, {}, False
    servers = [socketserver.ThreadingTCPServer(("127.0.0.1", 0), Mail), http.server.ThreadingHTTPServer(("127.0.0.1", 0), Stripe)]
    for x in servers:
        x.daemon_threads = True
        threading.Thread(target=x.serve_forever, daemon=True).start()
    a, b = (x.server_address[1] for x in servers)
    for k, v in {"SIGNUPS": "open", "MAIL_URL": f"smtp://127.0.0.1:{a}", "MAIL_FROM": "Studio <studio@example.com>",
                 "STRIPE_SECRET_KEY": "sk_test_x", "STRIPE_WEBHOOK_SECRET": HOOK,
                 "STRIPE_API_BASE": f"http://127.0.0.1:{b}"}.items():
        monkeypatch.setenv(k, v)
    for k in details.ASK:
        monkeypatch.setattr(details, k, "Given")
    yield site
    for x in servers:
        x.shutdown()


def token(to):
    """The secret in the last email to this address."""
    text = [t for who, t in Mail.box if who == to][-1]
    return re.search(r"https://studio\.example/\w+\S*#(\S+)", text).group(1)


def join(s, email, **k):
    s.post("/auth/signup", {"email": email, "terms": True, **k})
    c = s.app.test_client()
    s.post("/auth/join", {"token": token(email), "password": PW}, c=c)
    return c


def db():
    from web.store import WebStudio
    return WebStudio()


def uid(email):
    st = db()
    try:
        return st.one("SELECT id FROM users WHERE email=?", email)["id"]
    finally:
        st.close()


def buy(s, c, plan):
    s.post("/api/account/checkout", {"plan": plan}, c=c)
    id = list(Stripe.sessions)[-1]
    Stripe.sessions[id].update(status="complete", payment_status="paid")
    if plan == "studio":
        Stripe.sessions[id].update(payment_intent=None, subscription=subscription(Stripe.sessions[id]["customer"])["id"])
    return id


# ---------- signing up

def test_sign_up_is_shut_until_the_owner_opens_it(shop, monkeypatch):
    for name in ("SIGNUPS", "MAIL_URL"):
        with monkeypatch.context() as m:
            m.delenv(name)
            shop.post("/auth/signup", {"email": ANN, "terms": True}, 400)
            assert '"mode": "closed"' in shop.get("/signup", c=shop.app.test_client()).get_data(as_text=True)
    assert not Mail.box
    shop.post("/auth/signup", {"email": ANN}, 400)          # without accepting the terms
    shop.post("/auth/signup", {"email": ANN, "terms": "yes"}, 400)


def test_a_stranger_signs_up_by_email(shop):
    c = join(shop, ANN, plan="studio")
    assert "/start?plan=studio#" in Mail.box[0][1] and Mail.box[0][0] == ANN
    assert not c.get("/api/projects").get_json()
    got = shop.get("/api/account", c=c)
    assert (got["plan"], got["films"], got["checks"]["left"]) == ("free", {"used": 0, "limit": 1}, 1)
    shop.post("/auth/join", {"token": token(ANN), "password": PW}, 400)       # the link works once
    st = db()
    u = st.one("SELECT * FROM users WHERE email=?", ANN)
    assert u["origin"] == "signup" and u["terms_at"] and not u["is_admin"]
    st.close()


def test_the_page_does_not_tell_who_has_an_account(shop):
    join(shop, ANN)
    c = shop.app.test_client()
    for path in ("signup", "forgot"):
        replies = {json.dumps(shop.post(f"/auth/{path}", {"email": e, "terms": True}, c=c)) for e in (ANN, BOB)}
        assert len(replies) == 1
    assert "already has one" in [t for w, t in Mail.box if w == ANN][-2]
    st = db()                                               # asking for a password makes no account
    assert not st.one("SELECT 1 FROM users WHERE email='nobody@example.com'")
    st.close()


def test_links_do_not_follow_a_forged_host(shop):
    join(shop, ANN)
    shop.app.test_client().post("/auth/forgot", json={"email": ANN}, headers={**H, "Host": "evil.example"})
    assert "evil.example" not in Mail.box[-1][1] and "https://studio.example/reset#" in Mail.box[-1][1]


def test_a_new_password_closes_every_other_door(shop):
    c = join(shop, ANN)
    shop.post("/auth/forgot", {"email": ANN}, c=c)
    first = token(ANN)
    shop.post("/auth/forgot", {"email": ANN}, c=c)
    d = shop.app.test_client()
    shop.post("/auth/join", {"token": token(ANN), "password": "another password"}, c=d)
    shop.get("/api/account", 401, c=c)
    shop.post("/auth/join", {"token": first, "password": "a third password"}, 400)
    shop.post("/auth/login", {"email": ANN, "password": PW}, 400)
    shop.post("/auth/login", {"email": ANN, "password": "another password"})


def test_mail_cannot_be_used_to_flood_someone(shop):
    for _ in range(5):
        shop.post("/auth/forgot", {"email": ANN})
    shop.post("/auth/forgot", {"email": ANN}, 400)
    assert len(Mail.box) == 5
    for bad in ("a@b.example,c@d.example", "a@b.example\r\nBcc: c@d.example", "<a@b.example>"):
        shop.post("/auth/signup", {"email": bad, "terms": True}, 400)


# ---------- privacy between customers

def test_customers_cannot_reach_each_others_films(shop):
    a, b = join(shop, ANN), join(shop, BOB)
    p = shop.film(c=a)
    for c in (b, shop.c):                                   # another customer, and the site's owner
        assert not c.get("/api/projects").get_json()
        for path in ("", "/agents", "/text/SRC-001", "/script/1", "/part/x/0"):
            shop.get(f"/api/projects/{p}{path}", 404, c=c)
        for path in ("record/source", "fetch/SRC-001", "source/SRC-001", "attest/EVD-001", "gate/RESEARCH", "change/CHG-001",
                     "script", "doc/research_brief", "brief", "download", "delete", "agents/start", "agents/stop",
                     "agents/limit", "part/12345678/0"):
            shop.post(f"/api/projects/{p}/{path}", {"title": "Test film"}, 404, c=c)
    shop.get(f"/api/projects/{p}", c=a)
    shop.get("/api/people", 403, c=a)
    shop.post(f"/api/people/{uid(BOB)}/remove", {}, 403, c=a)
    shop.post("/api/people", {"email": ANN}, 400)           # the owner cannot make a way into a customer's account


def test_the_owner_still_opens_films_of_invited_people(shop):
    c, _ = shop.guest()
    p = shop.film(c=c)
    shop.film(title="Second", c=c)                          # invited people have no limits
    shop.get(f"/api/projects/{p}")
    assert len(shop.get("/api/projects")) == 2


def test_customers_never_spend_the_owners_money(shop):
    c = join(shop, ANN)
    p, n = shop.film(c=c), len(Claude.calls)
    for what in ("start", "limit"):
        shop.post(f"/api/projects/{p}/agents/{what}", {"role": RD, "limit": 5}, 403, c=c)
    assert len(Claude.calls) == n
    assert '"agents": false' in shop.get("/", c=c).get_data(as_text=True)


# ---------- limits

def test_film_and_storage_limits(shop, monkeypatch):
    from web import link, plans
    c = join(shop, ANN)
    p = shop.film(c=c)
    err = shop.post("/api/projects", {"title": "Two", "topic": "x"}, 400, c=c)["error"]
    assert "room for 1 film at a time" in err
    st = db()
    u = st.one("SELECT * FROM users WHERE email=?", ANN)
    text, bad = link.call(st, u, "create_film", {"title": "Two", "topic": "x"}, "")     # nor through Claude
    assert bad and "room for 1 film" in text
    job = re.search(r"job: (\S+)", link.call(st, u, "begin_work", {"film": p}, "")[0]).group(1)
    write = {"job": job, "key": "research_strategy", "content": "x" * 3000}
    assert not link.call(st, u, "put_document", write, "")[1]
    monkeypatch.setitem(plans.PLANS["free"], "storage_mb", 0.003)
    text, bad = link.call(st, u, "put_document", write, "")
    assert bad and "storage" in text
    st.close()
    shop.post(f"/api/projects/{p}/doc/research_strategy", {"content": "x"}, 400, c=c)
    r = c.post(f"/api/projects/{p}/part/12345678/0", data=b"x" * 100, headers=H)
    assert r.status_code == 400 and "storage" in r.get_json()["error"]
    shop.get(f"/api/projects/{p}", c=c)                     # reading, downloading and deleting stay possible
    shop.post(f"/api/projects/{p}/download", c=c)


def test_a_check_counts_once_per_script(shop):
    from studio.core import StudioError
    from web import plans
    join(shop, ANN)
    st, a = db(), uid(ANN)
    plans.take_check(st, a, "one")
    plans.take_check(st, a, "one")
    with pytest.raises(StudioError, match="no script checks left"):
        plans.take_check(st, a, "two")
    plans.return_check(st, a, "one")
    plans.take_check(st, a, "two")
    for x in range(3):
        plans.take_check(st, uid(OWNER), str(x))
    st.close()


# ---------- payments

def test_a_single_check_is_paid_once_and_counted_once(shop):
    from web import plans
    a, b = join(shop, ANN), join(shop, BOB)
    id = buy(shop, a, "check")
    sent = [x for m, path, x in Stripe.calls if m == "POST" and path == "checkout/sessions"][-1]
    assert sent["line_items[0][price_data][unit_amount]"] == str(plans.PLANS["check"]["price"] * 100) and sent["mode"] == "payment"
    shop.post("/api/account/checkout", {"plan": "check"}, c=b)
    got = shop.get(f"/api/account?paid={id}", c=b)          # someone else's payment
    assert not got["paid"] and got["checks"]["left"] == 1
    for _ in range(2):
        assert shop.get(f"/api/account?paid={id}", c=a)["checks"]["left"] == 2
        send_event(shop, "checkout.session.completed", {"id": id, "object": "checkout.session"})
    st, u = db(), uid(ANN)
    for ref in "xy":
        plans.take_check(st, u, ref)
    charge = {"id": "ch_1", "object": "charge", "refunded": True, "payment_intent": f"pi_{id}"}
    send_event(shop, "charge.refunded", charge)
    send_event(shop, "charge.refunded", charge)
    assert plans.summary(st, u)["checks"]["left"] == 0
    shop.get(f"/api/account?paid={buy(shop, a, 'check')}", c=a)
    assert plans.summary(st, u)["checks"]["left"] == 1      # the refund does not eat the next purchase
    st.close()


def test_unpaid_and_forged_messages_give_nothing(shop):
    c = join(shop, ANN)
    shop.post("/api/account/checkout", {"plan": "check"}, c=c)
    e = {"id": "cs_1", "object": "checkout.session", "payment_status": "paid"}
    send_event(shop, "checkout.session.completed", e)                       # Stripe itself says unpaid
    Stripe.sessions["cs_1"]["payment_status"] = "paid"
    send_event(shop, "checkout.session.completed", e, 400, secret="wrong")
    assert shop.get("/api/account", c=c)["checks"]["left"] == 1
    shop.post("/api/account/checkout", {"plan": "free"}, 400, c=c)
    shop.post("/api/account/checkout", {"plan": "check"}, 400)              # the owner has nothing to buy


def test_a_subscription_from_start_to_end(shop):
    from studio.core import StudioError
    from web import plans
    c = join(shop, ANN)
    shop.film(c=c)
    got = shop.get(f"/api/account?paid={buy(shop, c, 'studio')}", c=c)
    assert got["paid"] and got["plan"] == "studio" and got["checks"]["from"] == {"plan": 4, "free": 1, "credit": 0}
    shop.film(title="Second", c=c)
    assert "already have" in shop.post("/api/account/checkout", {"plan": "studio"}, 400, c=c)["error"]
    assert shop.post("/api/account/payment", {}, c=c)["to"].startswith("https://pay.example")
    st, u = db(), uid(ANN)
    for x in range(5):
        plans.take_check(st, u, f"s{x}")
    with pytest.raises(StudioError):
        plans.take_check(st, u, "s9")
    cus = Stripe.subs["sub_1"]["customer"]
    st.con.execute("UPDATE uses SET at=now() - interval '2 days'")
    subscription(cus)                                       # a new month
    send_event(shop, "customer.subscription.updated", {"id": "sub_1", "object": "subscription"})
    assert plans.summary(st, u)["checks"]["from"]["plan"] == 4
    subscription(cus, "past_due")                           # the card failed: films stay open, checks wait
    send_event(shop, "customer.subscription.updated", {"id": "sub_1", "object": "subscription"})
    with pytest.raises(StudioError, match="did not go through"):
        plans.take_check(st, u, "s9")
    subscription(cus, "active", id="sub_2")
    send_event(shop, "customer.subscription.created", {"id": "sub_2", "object": "subscription"})
    subscription(cus, "canceled")                           # late news about the old one changes nothing
    send_event(shop, "customer.subscription.deleted", {"id": "sub_1", "object": "subscription"})
    assert shop.get("/api/account", c=c)["plan"] == "studio"
    subscription(cus, "canceled", id="sub_2")
    send_event(shop, "customer.subscription.deleted", {"id": "sub_2", "object": "subscription"})
    assert shop.get("/api/account", c=c)["plan"] == "free"
    assert len(shop.get("/api/projects", c=c)) == 2         # nothing is taken away
    shop.post("/api/projects", {"title": "Third", "topic": "x"}, 400, c=c)
    st.close()


def test_a_lost_message_does_not_leave_a_plan_open_for_ever(shop):
    c = join(shop, ANN)
    shop.get(f"/api/account?paid={buy(shop, c, 'studio')}", c=c)
    st = db()
    st.con.execute("UPDATE billing SET period_end=?", (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=4),))
    st.close()
    assert shop.get("/api/account", c=c)["plan"] == "free"
    assert shop.get("/api/account?fresh=1", c=c)["plan"] == "studio"        # and asking Stripe puts it right


def test_real_payments_need_a_second_switch(shop, monkeypatch):
    from web import billing, plans
    monkeypatch.setattr(plans, "PROPOSED", True)
    assert billing.mode() == "test"
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_live_x")
    assert billing.mode() is None
    monkeypatch.setenv("PAYMENTS", "live")
    assert billing.mode() is None                           # still off while the prices are proposals
    monkeypatch.setattr(plans, "PROPOSED", False)
    assert billing.mode() == "live"
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET")
    assert billing.mode() is None


# ---------- leaving

def rows_with(value):
    """Every table that still holds a text, anywhere in a row."""
    st = db()
    try:
        names = [r["t"] for r in st.q("SELECT table_name AS t FROM information_schema.tables WHERE table_schema='studio'")]
        return [t for t in names if st.one(f'SELECT 1 AS x FROM "{t}" WHERE strpos("{t}"::text,?)>0 LIMIT 1', value)]
    finally:
        st.close()


def test_deleting_a_film_leaves_nothing_and_touches_nothing_else(shop):
    a, b = join(shop, ANN), join(shop, BOB)
    p, other, mine = shop.film(c=a), shop.film(c=b), shop.film()
    shop.post(f"/api/projects/{p}/record/source", {"title": "S", "source_type": "PRIMARY", "url": shop.pages + "/report"}, c=a)
    shop.post(f"/api/projects/{p}/fetch/SRC-001", c=a)
    shop.post(f"/api/projects/{p}/download", c=a)
    assert {"files", "parts", "log", "sources"} <= set(rows_with(p))
    shop.post(f"/api/projects/{p}/delete", {"title": "wrong"}, 400, c=a)
    shop.post(f"/api/projects/{p}/delete", {"title": "Test film"}, c=a)
    assert rows_with(p) == []
    shop.get(f"/api/projects/{other}", c=b)
    shop.get(f"/api/projects/{mine}")
    shop.post(f"/api/projects/{mine}/delete", {"title": "Test film"}, 400)     # the owner's films stay
    shop.film(c=a)                                          # and there is room for a new one


def test_history_is_still_append_only(shop):
    p = shop.film()
    st = db()
    for sql in ("DELETE FROM log", "UPDATE log SET actor='x'"):
        with pytest.raises(Exception, match="append-only"):
            st.con.execute(sql)
    with pytest.raises(Exception, match="append-only"), st.tx():
        st.con.execute("SELECT set_config('studio.erase',?,true)", ("another_film",))
        st.con.execute("DELETE FROM log WHERE project=?", (p,))
    st.close()


def test_deleting_an_account_stops_payment_first(shop):
    c = join(shop, ANN)
    p, who = shop.film(c=c), uid(ANN)
    shop.get(f"/api/account?paid={buy(shop, c, 'studio')}", c=c)
    shop.post("/api/account/checkout", {"plan": "check"}, c=c)
    shop.post("/api/account/delete", {"password": "wrong password"}, 400, c=c)
    Stripe.down = True
    shop.post("/api/account/delete", {"password": PW}, 400, c=c)
    shop.get(f"/api/projects/{p}", c=c)                     # nothing was deleted while charges could go on
    Stripe.down = False
    shop.post("/api/account/delete", {"password": PW}, c=c)
    assert Stripe.subs["sub_1"]["status"] == "canceled" and list(Stripe.sessions.values())[-1]["status"] == "expired"
    assert rows_with(p) == [] and rows_with(who) == []
    shop.get("/api/account", 401, c=c)
    shop.post("/auth/login", {"email": ANN, "password": PW}, 400)
    send_event(shop, "customer.subscription.deleted", {"id": "sub_1", "object": "subscription"})   # late news is harmless
    shop.post("/api/account/delete", {"password": PW}, 400)                 # never the owner


def test_removing_people(shop):
    c, _ = shop.guest()
    kept, a = shop.film(c=c), join(shop, ANN)
    gone = shop.film(c=a)
    shop.post(f"/api/people/{uid(GUEST)}/remove")
    shop.post(f"/api/people/{uid(ANN)}/remove")
    assert [x["slug"] for x in shop.get("/api/projects")] == [kept] and rows_with(gone) == []


def test_script_checks_of_an_invited_person_go_with_them(shop):
    c, _ = shop.guest()
    film, check, who = shop.film(c=c), shop.film(title="A check", c=c), uid(GUEST)
    st = db()
    st.con.execute("DELETE FROM films WHERE project=?", (check,))
    st.con.execute("CREATE TABLE IF NOT EXISTS checks (project TEXT PRIMARY KEY, user_id TEXT NOT NULL)")
    st.con.execute("INSERT INTO checks(project,user_id) VALUES(?,?)", (check, who))
    st.close()
    shop.post(f"/api/people/{who}/remove")
    shop.get(f"/api/projects/{film}")
    assert rows_with(check) == []


def test_an_older_database_gets_the_new_tables(shop):
    """The live site has version 2, one owner and one film. Both must survive, and the owner must stay without limits."""
    p = shop.film()
    st = db()
    st.con.execute("DROP TABLE billing,credits,uses")
    st.con.execute("ALTER TABLE users DROP COLUMN origin, DROP COLUMN terms_at")
    st.con.execute("DELETE FROM schema_version")
    st.con.execute("INSERT INTO schema_version VALUES(2)")
    st.close()
    shop.get(f"/api/projects/{p}")
    assert shop.get("/api/account")["house"] is True
    st = db()
    assert st.one("SELECT max(version) AS v FROM schema_version")["v"] == 2    # the version before still sees its own number
    st.close()


def test_pages(shop):
    c, anon = join(shop, ANN), shop.app.test_client()
    for path, mode in {"/login": "login", "/signup?plan=studio": "signup", "/forgot": "forgot", "/reset": "reset",
                       "/start?plan=<x>": "start"}.items():
        assert f'"mode": "{mode}"' in shop.get(path, c=anon).get_data(as_text=True)
    assert "Account and plan" in shop.get("/account", c=c).get_data(as_text=True)
    assert shop.get("/account", 302, c=anon).headers["Location"] == "/login"
    shop.app.test_client().post("/api/account/checkout", json={"plan": "check"})
    assert c.post("/api/account/delete", json={"password": PW}).status_code == 403     # another site cannot do it
