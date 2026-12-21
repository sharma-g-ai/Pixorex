"""Outgoing e-mail (invites, flagged delivery notes) over SMTP with STARTTLS."""

import logging
import smtplib
from email.message import EmailMessage

from ..config import settings
from ..core import Problem, not_configured

log = logging.getLogger("seastock")


class Mailer:
    def __init__(self, host: str, port: int, user: str | None, password: str | None, sender: str, portal_url: str):
        self.host, self.port, self.user, self.password, self.sender = host, port, user, password, sender
        self.portal_url = portal_url.rstrip("/")

    def send(self, to: list[str], subject: str, text: str) -> None:
        message = EmailMessage()
        message["From"], message["To"], message["Subject"] = self.sender, ", ".join(to), subject
        message.set_content(text)
        try:
            with smtplib.SMTP(self.host, self.port, timeout=15) as smtp:
                smtp.starttls()
                if self.user:
                    smtp.login(self.user, self.password or "")
                smtp.send_message(message)
        except (OSError, smtplib.SMTPException) as error:
            log.warning("Sending mail failed: %s", error)
            raise Problem(502, "mail-unavailable", "The e-mail could not be sent") from error


def provide_mailer() -> Mailer:
    s = settings()
    if not (s.smtp_host and s.mail_from and s.portal_url):
        raise not_configured("mail")
    return Mailer(s.smtp_host, s.smtp_port, s.smtp_user, s.smtp_password, s.mail_from, s.portal_url)
