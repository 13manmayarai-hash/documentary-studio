"""What each plan costs and allows. Prices and limits live only here: the pricing page, the account page and the
checkout all read them."""
import os

from studio.core import StudioError

from . import details, mail

PROPOSED = True             # the prices are proposals until the owner decides. Payments stay in test mode until then
CURRENCY = "usd"
CHECK_WORDS = 15_000        # one script check covers one script up to this length, with free re-checks
PLANS = {                   # price in whole dollars; per: "" free, "once", or "month"; films None: no limit
    "free": {"name": "Free", "price": 0, "per": "", "films": 1, "checks": 1, "words": CHECK_WORDS, "storage_mb": 50},
    "check": {"name": "Single check", "price": 39, "per": "once", "films": 1, "checks": 1, "words": CHECK_WORDS,
              "storage_mb": 50},
    "studio": {"name": "Studio", "price": 79, "per": "month", "films": None, "checks": 4, "words": CHECK_WORDS,
               "storage_mb": 2000},
}
PAID = ("active", "trialing", "past_due")       # past_due: the card failed and Stripe is still trying it
BIG = {"files": "body", "retrievals": "text", "documents": "content", "scripts": "body"}


def public():
    return {"plans": [{"id": k, **v} for k, v in PLANS.items()], "currency": CURRENCY, "proposed": PROPOSED,
            "open": signups_open()}


def signups_open():
    """Strangers can make an account only when the owner switched it on, only if the site can send email, and
    never while the terms they must accept are unfinished."""
    return os.environ.get("SIGNUPS") == "open" and mail.ready() and not details.missing()


# ---------- who has what

def account(st, user_id):
    # A subscription whose last known period ended days ago has lapsed, even if Stripe's message about it got lost.
    return st.one("SELECT u.id,u.email,u.is_admin,u.origin,b.customer,b.subscription,b.status,b.period_start,b.period_end,"
                  "b.ends,coalesce(b.period_end > now() - interval '3 days',false) AS current "
                  "FROM users u LEFT JOIN billing b ON b.user_id=u.id WHERE u.id=?", user_id)


def house(a):
    """The owner and the people the owner invited. They have no limits, and nothing to pay."""
    return bool(a["is_admin"]) or a["origin"] == "invited"


def current(a):
    return "studio" if a["status"] in PAID and a["current"] else "free"


def _checks(st, a):
    """How many checks are left, by where they come from. The plan's own are used first, because they lapse."""
    def used(source, since=None):
        return st.one("SELECT count(*) AS n FROM uses WHERE user_id=? AND source=? AND (?::timestamptz IS NULL OR at>=?)",
                      a["id"], source, since, since)["n"]
    month = 0
    if current(a) == "studio" and a["status"] != "past_due":
        month = PLANS["studio"]["checks"] - used("plan", a["period_start"])
    bought = st.one("SELECT coalesce(sum(n),0) AS n FROM credits WHERE user_id=?", a["id"])["n"]
    return {"plan": max(month, 0), "free": max(PLANS["free"]["checks"] - used("free"), 0),
            "credit": max(int(bought) - used("credit"), 0)}


def summary(st, user_id):
    a = account(st, user_id)
    if house(a):
        return {"plan": None, "name": "No limits", "house": True}
    plan, left = current(a), _checks(st, a)
    return {"plan": plan, "name": PLANS[plan]["name"], "house": False, "status": a["status"], "ends": bool(a["ends"]),
            "period_end": a["period_end"].isoformat() if a["period_end"] else None,
            "films": {"used": _films(st, user_id), "limit": PLANS[plan]["films"]},
            "storage": {"used": usage(st, user_id), "limit": PLANS[plan]["storage_mb"] * 1_000_000},
            "checks": {"left": sum(left.values()), "from": left}}


# ---------- limits

def _films(st, user_id):
    return st.one("SELECT count(*) AS n FROM films WHERE user_id=?", user_id)["n"]


def film_room(st, user_id):
    """Call inside the transaction that creates the film."""
    a = account(st, user_id)
    most = None if house(a) else PLANS[current(a)]["films"]
    if most is not None and _films(st, user_id) >= most:
        raise StudioError(f"The {PLANS[current(a)]['name']} plan has room for {most} film{'' if most == 1 else 's'} at a time. "
                          "Delete one, or choose a larger plan under Account and plan on the site")
    room(st, user_id)


def take_check(st, user_id, ref):
    """Use one script check. One ref counts once, so a corrected script that keeps its ref is checked again for free."""
    with st.tx():
        a = account(st, user_id)
        if house(a) or st.one("SELECT 1 AS x FROM uses WHERE user_id=? AND ref=?", user_id, ref):
            return
        source = next((k for k, n in _checks(st, a).items() if n), None)
        if not source:
            raise StudioError(
                "The last payment did not go through, so this month's checks are on hold. Update the card under Account and "
                "plan on the site" if a["status"] == "past_due" and a["current"] else
                "You have no script checks left. Buy one, or choose Studio, under Account and plan on the site")
        st.con.execute("INSERT INTO uses(user_id,ref,source) VALUES(?,?,?)", (user_id, ref, source))


def return_check(st, user_id, ref):
    """Give a check back when it failed through no fault of the customer."""
    st.con.execute("DELETE FROM uses WHERE user_id=? AND ref=?", (user_id, ref))


def project_tables(st):
    """Every table that holds part of a film. Read from the database, so that a new table cannot be forgotten."""
    return [r["t"] for r in st.q("SELECT c.table_name AS t FROM information_schema.columns c JOIN information_schema.tables t "
                                 "USING (table_schema,table_name) WHERE c.table_schema=current_schema() AND "
                                 "c.column_name='project' AND t.table_type='BASE TABLE' ORDER BY 1")]


def projects(st, user_id):
    out = set()
    for t in ("films", "checks"):       # script checks are projects of their own, without a film
        if t in project_tables(st):
            out |= {r["project"] for r in st.q(f"SELECT project FROM {t} WHERE user_id=?", user_id)}
    return sorted(out)


def usage(st, user_id):
    """Bytes stored for one person: files, texts, records, history and uploads under way."""
    parts = "SELECT coalesce(sum(octet_length(body)),0) AS n FROM parts WHERE starts_with(upload,?)"
    mine, args = projects(st, user_id), [f"{user_id}:"]
    if mine:
        for t in project_tables(st):
            size = f"octet_length({BIG[t]})" if t in BIG else f'octet_length("{t}"::text)'
            parts += f' UNION ALL SELECT coalesce(sum({size}),0) FROM "{t}" WHERE project=ANY(?)'
            args.append(mine)
    return int(st.one(f"SELECT sum(n) AS n FROM ({parts}) x", *args)["n"])


def room(st, user_id, extra=0):
    a = account(st, user_id)
    if not a or house(a):
        return
    most = PLANS[current(a)]["storage_mb"]
    if usage(st, user_id) + extra > most * 1_000_000:
        raise StudioError(f"This would go over the {most:,} MB of storage in your plan. Delete a film, or choose a larger plan "
                          "under Account and plan on the site. You can still open and download everything")
