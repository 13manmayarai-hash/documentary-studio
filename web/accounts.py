"""Accounts. The site is by invitation, because every film spends the owner's money."""
import datetime as dt
import hashlib
import hmac
import os
import re
import secrets

from studio.core import StudioError, now

LOGIN_DAYS, LINK_DAYS = 30, 7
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
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", e) or len(e) > 200:
        raise StudioError("Enter a valid email address")
    return e


def _later(days):
    return dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=days)


def limit(st, *who):
    """Slow down guessing: ten tries in fifteen minutes for one address or one visitor."""
    st.con.execute("DELETE FROM attempts WHERE at < now() - interval '1 day'")
    for w in who:
        st.con.execute("INSERT INTO attempts(who) VALUES(?)", (w,))
        if st.one("SELECT count(*) AS n FROM attempts WHERE who=? AND at > now() - interval '15 minutes'", w)["n"] > 10:
            raise StudioError("Too many attempts. Wait 15 minutes and try again")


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
    return token and st.one("SELECT u.id,u.email,u.is_admin FROM logins l JOIN users u ON u.id=l.user_id "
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
            st.con.execute("INSERT INTO users VALUES(?,?,NULL,1,?)", (owner["id"], email, now()))
        set_password(st, owner["id"], pw)
        return start_login(st, owner["id"])


def members(st):
    return st.q("SELECT id,email,is_admin,password IS NOT NULL AS joined,created_at FROM users ORDER BY created_at,email")


def make_link(st, email):
    """A link that lets one person choose a password: an invitation, or a reset."""
    email = clean_email(email)
    with st.tx():
        u = st.one("SELECT id FROM users WHERE email=?", email)
        if not u:
            u = {"id": secrets.token_hex(8)}
            st.con.execute("INSERT INTO users VALUES(?,?,NULL,0,?)", (u["id"], email, now()))
        t = secrets.token_urlsafe(32)
        st.con.execute("DELETE FROM links WHERE user_id=? OR expires < now()", (u["id"],))
        st.con.execute("INSERT INTO links VALUES(?,?,?)", (digest(t), u["id"], _later(LINK_DAYS)))
    return t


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
    with st.tx():
        u = st.one("SELECT is_admin FROM users WHERE id=?", user_id)
        if not u or u["is_admin"]:
            raise StudioError("The owner's account cannot be removed")
        n = st.one("SELECT count(*) AS n FROM films WHERE user_id=?", user_id)["n"]
        owner = st.one("SELECT id FROM users WHERE is_admin=1")["id"]
        st.con.execute("UPDATE films SET user_id=? WHERE user_id=?", (owner, user_id))
        st.con.execute("DELETE FROM users WHERE id=?", (user_id,))
    return {"message": f"Removed. Their films are now yours: {n}" if n else "Removed"}
