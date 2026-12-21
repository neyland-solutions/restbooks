"""Sending a sign-in code by email, over any SMTP server (a firm's own, or a mail service's SMTP door).
Python's own smtplib; nothing else. The login and its password come from the environment
(LEDGER_SMTP_*, read by auth.Settings) and are never logged.

For a first try on one machine there is a stand-in that writes the code to the server's log instead
(LEDGER_EMAIL_CODES_TO_LOG=1). auth.Settings allows it only when the site's address is this machine.
"""
import dataclasses
import smtplib
import ssl
import sys
from email.message import EmailMessage

TIMEOUT_SECONDS = 15


class MailError(Exception):
    """The code could not be handed to the mail server. Says why in a few words, never with a login."""


@dataclasses.dataclass(frozen=True)
class Smtp:
    host: str
    port: int
    sender: str                                 # the From address
    security: str = "starttls"                  # starttls (port 587), tls (port 465), or none (a relay on a private network)
    user: str | None = None
    login_key: str | None = dataclasses.field(default=None, repr=False)


def message(site: str, sender: str, to: str, code: str, minutes: int) -> EmailMessage:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = sender, to, f"Your sign-in code: {code}"
    m.set_content(f"Your code to sign in to {site} is\n\n    {code}\n\n"
                  f"It works once, for {minutes} minutes. If you did not ask for it, ignore this email: "
                  "nobody can sign in without the code.\n")
    return m


class SmtpMailer:
    def __init__(self, smtp: Smtp):
        self.smtp = smtp

    def send_code(self, site: str, to: str, code: str, minutes: int) -> None:
        s = self.smtp
        m = message(site, s.sender, to, code, minutes)
        try:
            if s.security == "tls":
                server = smtplib.SMTP_SSL(s.host, s.port, timeout=TIMEOUT_SECONDS, context=ssl.create_default_context())
            else:
                server = smtplib.SMTP(s.host, s.port, timeout=TIMEOUT_SECONDS)
            with server:
                if s.security == "starttls":
                    server.starttls(context=ssl.create_default_context())
                if s.user:
                    server.login(s.user, s.login_key or "")
                server.send_message(m)
        except (OSError, smtplib.SMTPException) as e:
            raise MailError(f"the mail server did not take it ({type(e).__name__})") from None


class LogMailer:
    """Writes the code to the server's log (stderr). Only for a first try on this machine."""

    def send_code(self, site: str, to: str, code: str, minutes: int) -> None:
        print(f"Sign-in code for {to}: {code} (good {minutes} minutes; LEDGER_EMAIL_CODES_TO_LOG is on)", file=sys.stderr, flush=True)
