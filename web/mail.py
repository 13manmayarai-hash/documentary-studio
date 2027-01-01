"""Email, over any provider's SMTP server. MAIL_URL is smtps://user:password@host:465 or smtp://user:password@host:587,
with special characters in the password percent-encoded. MAIL_FROM is the sender's address."""
import os
import smtplib
import ssl
import sys
from email.message import EmailMessage
from urllib.parse import unquote, urlsplit

from studio.core import StudioError


def ready():
    return bool(os.environ.get("MAIL_URL") and os.environ.get("MAIL_FROM"))


def send(to, subject, text):
    if not ready():
        raise StudioError("This site cannot send email yet")
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = os.environ["MAIL_FROM"], to, subject
    m.set_content(text)
    u = urlsplit(os.environ["MAIL_URL"])
    try:
        safe = ssl.create_default_context()
        if u.scheme == "smtps":
            s = smtplib.SMTP_SSL(u.hostname, u.port or 465, timeout=15, context=safe)
        else:
            s = smtplib.SMTP(u.hostname, u.port or 587, timeout=15)
        with s:
            if u.scheme != "smtps" and u.hostname not in ("127.0.0.1", "localhost"):
                s.starttls(context=safe)            # never send the password or a sign-in link in the open
            if u.username:
                s.login(unquote(u.username), unquote(u.password or ""))
            s.send_message(m, to_addrs=[to])
    except (OSError, smtplib.SMTPException, ValueError) as e:
        print(f"email not sent: {type(e).__name__}", file=sys.stderr)
        raise StudioError("The email could not be sent. Try again in a few minutes") from None
