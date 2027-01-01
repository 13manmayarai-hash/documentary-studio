"""Payments, through Stripe's own checkout and customer pages. Card details never reach this site. What someone has paid for
is always read back from Stripe, never taken from the browser."""
import datetime as dt
import hashlib
import os
import sys

from studio.core import StudioError

from . import plans, runner
from .plans import PLANS


def mode():
    """test, live, or None. Real payments need a second switch, so that a pasted key alone cannot charge anyone."""
    key = os.environ.get("STRIPE_SECRET_KEY") or ""
    if not os.environ.get("STRIPE_WEBHOOK_SECRET"):
        return None
    if key.startswith(("sk_test_", "rk_test_")):
        return "test"
    return "live" if key.startswith(("sk_live_", "rk_live_")) and os.environ.get("PAYMENTS") == "live" \
        and not plans.PROPOSED else None


def client():
    import stripe           # large, and most requests do not need it
    if not mode():
        raise StudioError("Payments are not switched on yet")
    base = os.environ.get("STRIPE_API_BASE")
    return stripe.StripeClient(os.environ["STRIPE_SECRET_KEY"], base_addresses={"api": base} if base else None,
                               max_network_retries=2)


def told(fn):
    """Say in plain words that Stripe failed. The details go to the site's log."""
    def run(*a, **k):
        import stripe
        try:
            return fn(*a, **k)
        except stripe.StripeError as e:
            print(f"stripe: {type(e).__name__} {e.code} {e.request_id}", file=sys.stderr)
            raise StudioError("The payment service did not accept this. Nothing was changed. Try again in a few minutes") from None
    return run


def _customer(st, api, a):
    if a["customer"]:
        return a["customer"]
    c = api.v1.customers.create({"email": a["email"], "metadata": {"user_id": a["id"]}},
                                {"idempotency_key": f"customer-{a['id']}"})
    st.con.execute("INSERT INTO billing(user_id,customer) VALUES(?,?) ON CONFLICT (user_id) DO UPDATE SET "
                   "customer=excluded.customer", (a["id"], c.id))
    return c.id


def _close_open_checkouts(api, customer, only=None):
    for s in api.v1.checkout.sessions.list({"customer": customer, "status": "open", "limit": 100}).data:
        if only in (None, s.mode):
            api.v1.checkout.sessions.expire(s.id)


@told
def checkout(st, user_id, plan, site):
    a, p = plans.account(st, user_id), PLANS.get(plan)
    if not p or not p["price"]:
        raise StudioError("Choose a plan")
    if plans.house(a):
        raise StudioError("Your account has no limits, so there is nothing to buy")
    api, monthly = client(), p["per"] == "month"
    customer = _customer(st, api, a)
    if monthly:
        # Ask Stripe, not our own copy: paying twice for the same month is the mistake to avoid.
        if any(s.status not in ("canceled", "incomplete_expired")
               for s in api.v1.subscriptions.list({"customer": customer, "status": "all", "limit": 100}).data):
            raise StudioError("You already have this plan. Use Manage payment to change the card or cancel")
        _close_open_checkouts(api, customer, "subscription")
    price = {"currency": plans.CURRENCY, "unit_amount": p["price"] * 100, "product_data": {
        "name": f"Documentary Studio: {p['name']}"}}
    if monthly:
        price["recurring"] = {"interval": "month"}
    s = api.v1.checkout.sessions.create({
        "mode": "subscription" if monthly else "payment", "customer": customer, "client_reference_id": user_id,
        "line_items": [{"price_data": price, "quantity": 1}], "metadata": {"plan": plan},
        "success_url": f"{site}/account?paid={{CHECKOUT_SESSION_ID}}", "cancel_url": f"{site}/account"})
    return {"to": s.url}


@told
def portal(st, user_id, site):
    """Stripe's page for the card, the invoices and cancelling."""
    a = plans.account(st, user_id)
    if not a["customer"]:
        raise StudioError("There is no payment to manage yet")
    api = client()
    account = hashlib.sha256(os.environ["STRIPE_SECRET_KEY"].encode()).hexdigest()[:12]
    config = runner._setting(st, f"portal:{account}", lambda: api.v1.billing_portal.configurations.create({"features": {
        "invoice_history": {"enabled": True}, "payment_method_update": {"enabled": True},
        "customer_update": {"enabled": True, "allowed_updates": ["address", "tax_id"]},
        "subscription_cancel": {"enabled": True, "mode": "at_period_end"}}}).id)
    return {"to": api.v1.billing_portal.sessions.create({"customer": a["customer"], "configuration": config,
                                                         "return_url": f"{site}/account"}).url}


# ---------- what was paid

def _time(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc) if t else None


def _read_subscription(st, api, sub_id):
    s = api.v1.subscriptions.retrieve(sub_id)
    b = st.one("SELECT * FROM billing WHERE customer=?", str(s.customer))
    if not b or (b["subscription"] not in (None, s.id) and b["status"] in plans.PAID and s.status not in plans.PAID):
        return          # a deleted account, or news about an older subscription
    item = s["items"].data[0]
    st.con.execute("UPDATE billing SET subscription=?,status=?,period_start=?,period_end=?,ends=? WHERE user_id=?",
                   (s.id, s.status, _time(item.current_period_start), _time(item.current_period_end),
                    int(bool(s.cancel_at_period_end or s.cancel_at)), b["user_id"]))


def _read_checkout(st, api, session_id, user_id=None):
    s = api.v1.checkout.sessions.retrieve(session_id)
    b = st.one("SELECT user_id FROM billing WHERE customer=?", str(s.customer))
    if not b or (user_id and b["user_id"] != user_id):
        return False
    if s.mode == "subscription" and s.subscription:
        _read_subscription(st, api, str(s.subscription))
        return s.payment_status == "paid"
    if s.mode == "payment" and s.payment_status == "paid":
        st.con.execute("INSERT INTO credits(id,user_id,n,payment) VALUES(?,?,?,?) ON CONFLICT DO NOTHING",
                       (s.id, b["user_id"], PLANS["check"]["checks"], str(s.payment_intent)))
        return True
    return False


@told
def refresh(st, user_id, session_id=None):
    """Bring one person up to date without waiting for Stripe's message. True when this checkout is theirs and paid."""
    if not mode():
        return False
    a = plans.account(st, user_id)
    if session_id:
        return _read_checkout(st, client(), session_id, user_id)
    if a["subscription"] and not (a["status"] == "canceled" or a["period_end"] > dt.datetime.now(dt.timezone.utc)):
        _read_subscription(st, client(), a["subscription"])
    return False


def event(st, body, signature):
    """Stripe's messages. An error here makes Stripe send the message again later."""
    import stripe
    api = client()
    try:
        e = api.construct_event(body, signature, os.environ["STRIPE_WEBHOOK_SECRET"])
    except (ValueError, stripe.SignatureVerificationError):
        raise StudioError("This message is not from Stripe") from None
    o = e.data.object
    if e.type in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
        _read_checkout(st, api, o.id)
    elif e.type in ("customer.subscription.created", "customer.subscription.updated", "customer.subscription.deleted"):
        _read_subscription(st, api, o.id)
    elif (e.type == "charge.refunded" and o.refunded) or e.type == "charge.dispute.created":
        _refunded(st, str(o.payment_intent))


def _refunded(st, payment):
    with st.tx():
        c = st.con.execute("UPDATE credits SET n=0 WHERE payment=? AND n>0 RETURNING user_id", (payment,)).fetchone()
        if not c:
            return
        n = st.one("SELECT (SELECT sum(n) FROM credits WHERE user_id=?) - (SELECT count(*) FROM uses WHERE user_id=? AND "
                   "source='credit') AS n", c["user_id"], c["user_id"])["n"]
        if n < 0:           # it was already used: settle it here, so that it does not eat the next one they buy
            st.con.execute("UPDATE uses SET source='refunded' WHERE ctid=(SELECT ctid FROM uses WHERE user_id=? AND "
                           "source='credit' ORDER BY at LIMIT 1)", (c["user_id"],))


@told
def end(st, user_id):
    """Stop all charges at once. Runs before an account is deleted, and must succeed first."""
    a = plans.account(st, user_id)
    if not a["customer"]:
        return
    api = client()
    _close_open_checkouts(api, a["customer"])
    for s in api.v1.subscriptions.list({"customer": a["customer"], "status": "all", "limit": 100}).data:
        if s.status not in ("canceled", "incomplete_expired"):
            api.v1.subscriptions.cancel(s.id)
