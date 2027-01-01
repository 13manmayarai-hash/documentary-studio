"""Accounts. The owner invites people, who work without limits. When the owner opens sign-up, strangers can join too: those
are customers, with a plan, and the owner cannot open their films."""
import datetime as dt
import hashlib
import hmac
import os
import re
import secrets

from studio.core import StudioError, now

from . import billing, mail, plans, runner

LOGIN_DAYS, LINK_DAYS = 30, 7
SIGN_UP_HOURS, RESET_HOURS, MAILS_A_DAY = 24, 1, 300
N, R, P = 2 ** 15, 8, 1


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def hash_password(pw):
    if len(pw) < 10:
        raise StudioError("Use a password of at least 10 characters")
    if len(pw) > 200:
        raise StudioError("That password is too long")
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}${_scrypt(pw, salt).hex()}"


def _scrypt(pw, salt):
    return hashlib.scrypt(pw.encode(), salt=salt, n=N, r=R, p=P, maxmem=2 ** 26, dklen=32)


def password_ok(pw, stored):
    salt, want = (stored or f"{'00' * 16}${'00' * 32}").split("$")     # same work when there is no such account
    return hmac.compare_digest(_scrypt(pw[:200], bytes.fromhex(salt)), bytes.fromhex(want))


def clean_email(e):
    e = (e or "").strip().lower()
    if not re.fullmatch(r"[^@\s,;:<>()\[\]\"\\]+@[^@\s,;:<>()\[\]\"\\]+\.[^@\s,;:<>()\[\]\"\\]+", e) or len(e) > 200:
        raise StudioError("Enter a valid email address")
    return e


def _later(days=0, hours=0):
    return dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=days, hours=hours)


def limit(st, *who, most=10, minutes=15):
    """Slow down guessing: ten tries in fifteen minutes for one address or one visitor."""
    st.con.execute("DELETE FROM attempts WHERE at < now() - interval '1 day'")
    for w in who:
        st.con.execute("INSERT INTO attempts(who) VALUES(?)", (w,))
        if st.one("SELECT count(*) AS n FROM attempts WHERE who=? AND at > now() - make_interval(mins=>?)", w, minutes)["n"] > most:
            raise StudioError("Too many attempts. " + (
                "Try again tomorrow" if minutes > 60 else f"Wait {minutes} minutes and try again"))


def worked(st, *who):
    """A successful try does not count towards the limit."""
    for w in who:
        st.con.execute("DELETE FROM attempts WHERE ctid=(SELECT ctid FROM attempts WHERE who=? ORDER BY at DESC LIMIT 1)", (w,))


def start_login(st, user_id):
    t = secrets.token_urlsafe(32)
    st.con.execute("DELETE FROM logins WHERE expires < now()")
    st.con.execute("INSERT INTO logins VALUES(?,?,?)", (digest(t), user_id, _later(LOGIN_DAYS)))
    return t


def login(st, email, pw, visitor):
    email = clean_email(email)
    limit(st, f"email:{email}", f"ip:{visitor}")
    u = st.one("SELECT * FROM users WHERE email=?", email)
    if not password_ok(pw or "", u and u["password"]) or not u:
        raise StudioError("That email and password do not match")
    worked(st, f"email:{email}", f"ip:{visitor}")
    return start_login(st, u["id"])


def who(st, token):
    return token and st.one("SELECT u.id,u.email,u.is_admin,u.origin FROM logins l JOIN users u ON u.id=l.user_id "
                            "WHERE l.token=? AND l.expires > now()", digest(token))


def logout(st, token):
    st.con.execute("DELETE FROM logins WHERE token=?", (digest(token),))


def set_password(st, user_id, pw):
    st.con.execute("UPDATE users SET password=? WHERE id=?", (hash_password(pw), user_id))
    st.con.execute("DELETE FROM logins WHERE user_id=?", (user_id,))
    st.con.execute("DELETE FROM links WHERE user_id=?", (user_id,))
    st.con.execute("DELETE FROM oauth WHERE user_id=?", (user_id,))


def setup(st, code, email, pw, visitor):
    """The owner's account. The setup code is set in the host's settings, and also resets a forgotten password."""
    limit(st, f"setup:{visitor}")
    want = os.environ.get("SETUP_CODE") or ""
    if len(want) < 12:
        raise StudioError("Set SETUP_CODE in the site's environment variables first: 12 or more characters")
    if not hmac.compare_digest((code or "").encode(), want.encode()):
        raise StudioError("The setup code is not right")
    email = clean_email(email)
    with st.tx():
        owner = st.one("SELECT * FROM users WHERE is_admin=1")
        if owner and owner["email"] != email:
            raise StudioError("The owner's account uses another email address")
        if not owner:
            owner = {"id": secrets.token_hex(8)}
            st.con.execute("INSERT INTO users(id,email,is_admin,created_at) VALUES(?,?,1,?)", (owner["id"], email, now()))
        set_password(st, owner["id"], pw)
        return start_login(st, owner["id"])


def members(st):
    return st.q("SELECT u.id,u.email,u.is_admin,u.origin,u.password IS NOT NULL AS joined,u.created_at,b.status AS paying "
                "FROM users u LEFT JOIN billing b ON b.user_id=u.id ORDER BY u.created_at,u.email")


def make_link(st, email):
    """A link that lets one person choose a password: an invitation, or a reset."""
    email = clean_email(email)
    with st.tx():
        u = st.one("SELECT id,origin FROM users WHERE email=?", email)
        if u and u["origin"] == "signup":
            raise StudioError("This person signed up themselves, so only they can choose a new password, by email")
        if not u:
            u = {"id": secrets.token_hex(8)}
            st.con.execute("INSERT INTO users(id,email,created_at) VALUES(?,?,?)", (u["id"], email, now()))
        st.con.execute("DELETE FROM links WHERE user_id=? OR expires < now()", (u["id"],))
        return _link(st, u["id"], _later(LINK_DAYS))


def _link(st, user_id, expires):
    t = secrets.token_urlsafe(32)
    st.con.execute("INSERT INTO links VALUES(?,?,?)", (digest(t), user_id, expires))
    return t


# ---------- by email: signing up and choosing a new password. The page says the same thing whether or not an address has an
# account, so that nobody can find out who uses the site. Only the email tells.

def _may_mail(st, email, visitor):
    limit(st, f"mail:{email}", most=5, minutes=60)
    limit(st, f"mailer:{visitor}", most=10, minutes=60)
    limit(st, "mail", most=MAILS_A_DAY, minutes=1440)      # a flood must not burn the site's good name with mail providers


def sign_up(st, email, agreed, visitor, site, plan=None):
    if not plans.signups_open():
        raise StudioError("New accounts are not open yet")
    if agreed is not True:
        raise StudioError("Accept the terms to create an account")
    email = clean_email(email)
    _may_mail(st, email, visitor)
    with st.tx():
        st.con.execute("DELETE FROM users u WHERE origin='signup' AND password IS NULL AND NOT EXISTS "
                       "(SELECT 1 FROM links l WHERE l.user_id=u.id AND l.expires > now())")
        u = st.one("SELECT id,password,origin FROM users WHERE email=?", email)
        if u and u["password"]:
            t = None
        else:
            if not u:
                u = {"id": secrets.token_hex(8), "origin": "signup"}
                st.con.execute("INSERT INTO users(id,email,created_at,origin) VALUES(?,?,?,'signup')", (u["id"], email, now()))
            st.con.execute("UPDATE users SET terms_at=now() WHERE id=?", (u["id"],))
            t = _link(st, u["id"], _later(hours=SIGN_UP_HOURS))
    if not t:
        return _send_reset(st, u["id"], email, site, "You asked for a new account, but this address already has one. Sign in "
                           f"at {site}/login. If you forgot the password, choose a new one here:")
    # Someone the owner already invited joins as invited, on the page that says what the owner can see.
    page = "start" if u["origin"] == "signup" else "join"
    buy = f"?plan={plan}" if plan in plans.PLANS and plans.PLANS[plan]["price"] and page == "start" else ""
    mail.send(email, "Finish creating your Documentary Studio account",
              f"Choose a password to open your account:\n\n{site}/{page}{buy}#{t}\n\nThe link works once, for {SIGN_UP_HOURS} "
              "hours. If you did not ask for this, ignore this email. No account opens without a password.\n")


def _send_reset(st, user_id, email, site, why):
    t = _link(st, user_id, _later(hours=RESET_HOURS))
    mail.send(email, "Choose a new password for Documentary Studio",
              f"{why}\n\n{site}/reset#{t}\n\nThe link works once, for {RESET_HOURS} hour. A new password signs you out "
              "everywhere and disconnects Claude. If you did not ask for this, ignore this email. Your password stays the same.\n")


def forgot(st, email, visitor, site):
    if not mail.ready():
        raise StudioError("This site cannot send email yet. Ask the site's owner for a new link")
    email = clean_email(email)
    _may_mail(st, email, visitor)
    u = st.one("SELECT id FROM users WHERE email=?", email)
    if u:
        return _send_reset(st, u["id"], email, site, "Someone asked to choose a new password for this account. Do it here:")
    mail.send(email, "No Documentary Studio account for this address",
              "Someone asked for a new password, but this address has no account. If it was you, try the address you signed up "
              "with. Otherwise ignore this email.\n")


def link_owner(st, token):
    return st.one("SELECT u.id,u.email FROM links l JOIN users u ON u.id=l.user_id WHERE l.token=? AND l.expires > now()",
                  digest(token or ""))


def join(st, token, pw):
    with st.tx():
        u = link_owner(st, token)
        if not u:
            raise StudioError("This link has been used or has expired. Ask for a new one")
        set_password(st, u["id"], pw)
        return start_login(st, u["id"])


def remove(st, user_id):
    u = st.one("SELECT is_admin,origin FROM users WHERE id=?", user_id)
    if not u or u["is_admin"]:
        raise StudioError("The owner's account cannot be removed")
    if u["origin"] == "signup":         # a customer's films are theirs: they go with the account, never to the owner
        erase_account(st, user_id)
        return {"message": "Removed, with everything they made"}
    with st.tx():
        n = st.one("SELECT count(*) AS n FROM films WHERE user_id=?", user_id)["n"]
        owner = st.one("SELECT id FROM users WHERE is_admin=1")["id"]
        st.con.execute("UPDATE films SET user_id=? WHERE user_id=?", (owner, user_id))
        for p in plans.projects(st, user_id):       # what is left are script checks, which only their maker may open
            erase_project(st, p)
        st.con.execute("DELETE FROM users WHERE id=?", (user_id,))
    return {"message": f"Removed. Their films are now yours: {n}" if n else "Removed"}


# ---------- erasing

def _halt(st, p):
    """An agent that runs on the owner's key must not go on costing money for a film that is gone."""
    if st.one(f"SELECT 1 AS x FROM runs WHERE project=? AND linked=0 AND status IN {runner.ACTIVE}", p):
        runner.stop(st, p)


def erase_project(st, p):
    """Remove one film, or one script check, with its files and its whole history. There is no way back."""
    with st.tx():
        st.con.execute("SELECT set_config('studio.erase',?,true)", (p,))        # the history lets go of this film only
        for t in plans.project_tables(st):
            st.con.execute(f'DELETE FROM "{t}" WHERE project=?', (p,))
        st.con.execute("DELETE FROM projects WHERE slug=?", (p,))
        st.con.execute("DELETE FROM parts WHERE split_part(upload,':',2)=?", (p,))
        st.con.execute("SELECT set_config('studio.erase','',true)")


def delete_film(st, u, p, title):
    if u["is_admin"]:
        raise StudioError("The owner's films cannot be deleted from the site")
    if not st.one("SELECT 1 AS x FROM films WHERE project=? AND user_id=?", p, u["id"]):
        raise StudioError("Only the person who made a film can delete it")
    if (title or "").strip().casefold() != st.project(p)["title"].strip().casefold():
        raise StudioError("Type the film's title exactly as it is shown")
    _halt(st, p)
    erase_project(st, p)
    return {"message": "Deleted"}


def erase_account(st, user_id):
    billing.end(st, user_id)            # first, and it must succeed: nobody pays for an account they deleted
    for p in plans.projects(st, user_id):
        _halt(st, p)
    with st.tx():
        for p in plans.projects(st, user_id):
            erase_project(st, p)
        st.con.execute("DELETE FROM parts WHERE starts_with(upload,?)", (f"{user_id}:",))
        st.con.execute("DELETE FROM users WHERE id=?", (user_id,))      # sign-ins, links, plan and purchases go with it


def delete_account(st, u, pw, visitor):
    if u["is_admin"]:
        raise StudioError("The owner's account cannot be deleted from the site")
    limit(st, f"email:{u['email']}", f"ip:{visitor}")
    if not password_ok(pw or "", st.one("SELECT password FROM users WHERE id=?", u["id"])["password"]):
        raise StudioError("That is not your password")
    erase_account(st, u["id"])
    return {"message": "Your account and everything in it is deleted"}
