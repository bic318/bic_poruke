"""Emailing tax statements as PDF attachments (Django's email settings, see config/settings.py)."""
import datetime as dt
import logging
import re
import smtplib
import socket
import ssl
import time
from html import unescape

from django.conf import settings
from django.core.mail import EmailMessage, get_connection
from django.db.models import Sum
from django.utils import timezone

from ..models import Activity, Donation, HouseholdMember, StatementBatch, StatementEmail, StatementSent
from . import docs, pdf
from .core import money


def ready():
    return bool(getattr(settings, "EMAIL_READY", False))


_good_mode = None        # the port/security that worked last time (so we don't retry every email)


def _modes():
    s = settings
    mine = (s.EMAIL_PORT, bool(s.EMAIL_USE_SSL), bool(s.EMAIL_USE_TLS))
    out = [_good_mode] if _good_mode else []
    for m in (mine, (587, False, True), (465, True, False)):
        if m not in out:
            out.append(m)
    return out


def _backend():
    """Our SMTP backend (fixed EHLO name) when the site sends by SMTP; tests keep Django's test backend."""
    if settings.EMAIL_BACKEND == "django.core.mail.backends.smtp.EmailBackend":
        return "donacije.smtp_backend.EmailBackend"
    return None


def diagnose():
    """Step-by-step check of the email connection, for the 'Check email connection' page.
    Returns a list of (step, ok, detail). Never shows the password itself."""
    from django.core.mail.utils import DNS_NAME

    s = settings
    steps = []
    pw = s.EMAIL_HOST_PASSWORD or ""
    user = s.EMAIL_HOST_USER or ""
    steps.append(("Settings", bool(s.EMAIL_HOST and user and pw),
                  f"EMAIL_HOST={s.EMAIL_HOST!r} · EMAIL_PORT={s.EMAIL_PORT} · SSL={s.EMAIL_USE_SSL} · TLS={s.EMAIL_USE_TLS} · "
                  f"EMAIL_HOST_USER={user!r} · password: {len(pw)} characters"
                  f"{', ' + str(pw.count(' ')) + ' spaces' if ' ' in pw else ''}"
                  f"{', starts/ends with a space!' if pw != pw.strip() else ''} · DEFAULT_FROM_EMAIL={s.DEFAULT_FROM_EMAIL!r}"))
    steps.append(("Name given to the server (EHLO)", True,
                  f"site uses {s.EMAIL_LOCAL_HOSTNAME!r} (this machine calls itself {DNS_NAME.get_fqdn()!r})"))
    try:
        ips = sorted({a[4][0] for a in socket.getaddrinfo(s.EMAIL_HOST, 587, proto=socket.IPPROTO_TCP)})
        steps.append(("DNS lookup", True, ", ".join(ips)))
    except OSError as e:
        steps.append(("DNS lookup", False, f"{type(e).__name__}: {e}"))
        return steps
    for port, use_ssl in ((587, False), (465, True)):
        label = f"Port {port} ({'SSL' if use_ssl else 'STARTTLS'})"
        got, step = [], "connect"
        try:
            t0 = time.monotonic()
            cls = smtplib.SMTP_SSL if use_ssl else smtplib.SMTP
            kw = {"context": ssl.create_default_context()} if use_ssl else {}
            c = cls(timeout=15, local_hostname=s.EMAIL_LOCAL_HOSTNAME, **kw)
            c._host = s.EMAIL_HOST          # the server's name for the encrypted connection (as the real sending does)
            code, banner = c.connect(s.EMAIL_HOST, port)
            got.append(f"connected in {time.monotonic() - t0:.1f}s, server says {code} {banner.decode(errors='replace')[:80]}")
            step = "EHLO"
            code, msg = c.ehlo()
            got.append(f"EHLO → {code}")
            if not use_ssl:
                step = "STARTTLS"
                code, msg = c.starttls(context=ssl.create_default_context())
                got.append(f"STARTTLS → {code}")
                step = "EHLO after STARTTLS"
                code, msg = c.ehlo()
                got.append(f"EHLO → {code} ({'AUTH offered' if c.has_extn('auth') else 'no AUTH offered'})")
            if user and pw:
                step = "login"
                code, msg = c.login(user, pw)
                got.append(f"login → {code} OK")
            c.quit()
            steps.append((label, True, " · ".join(got)))
        except Exception as e:
            steps.append((label, False, " · ".join(got + [f"failed at {step}: {type(e).__name__}: {e}"])[:600]))
    return steps


def mode_label(m):
    return f"{settings.EMAIL_HOST}:{m[0]} {'SSL' if m[1] else 'STARTTLS' if m[2] else 'plain'}"


def open_connection():
    """An open SMTP connection. If the server hangs up (wrong port/security for it), tries
    587 STARTTLS and 465 SSL too. Returns (connection, mode). Login errors are raised at once."""
    global _good_mode
    tried = []
    for m in _modes():
        conn = get_connection(backend=_backend(), host=settings.EMAIL_HOST, port=m[0], use_ssl=m[1], use_tls=m[2],
                              fail_silently=False, timeout=getattr(settings, "EMAIL_TIMEOUT", 30))
        try:
            conn.open()
        except smtplib.SMTPAuthenticationError:
            raise
        except (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError, ssl.SSLError, ConnectionError, socket.timeout,
                OSError) as e:
            tried.append(f"{mode_label(m)} → {type(e).__name__}: {e}")
            continue
        _good_mode = m
        return conn, m
    raise smtplib.SMTPServerDisconnected("Could not connect. Tried: " + " | ".join(tried))


def explain(e):
    """A plain-language hint for an email error."""
    if isinstance(e, smtplib.SMTPAuthenticationError):
        return ("The mail server refused the login. Check EMAIL_HOST_USER (the full email address) and EMAIL_HOST_PASSWORD. "
                "For Google Workspace it must be an App password (16 letters), not the normal password.")
    if isinstance(e, smtplib.SMTPSenderRefused):
        return "The server refused the sender. DEFAULT_FROM_EMAIL must be the same mailbox as EMAIL_HOST_USER (or an alias of it)."
    if isinstance(e, smtplib.SMTPRecipientsRefused):
        return "The server refused the recipient address."
    text = str(e)
    if "Could not connect" in text or isinstance(e, (socket.timeout, OSError)):
        return ("The site could not talk to the mail server on port 587 or 465. Check EMAIL_HOST "
                "(e.g. smtp.gmail.com, no spaces), and that sending by SMTP is allowed for that mailbox.")
    return ""


def send_test(to):
    """Sends a short test email. Returns the mode that worked."""
    conn, m = open_connection()
    try:
        EmailMessage(subject="Test – BIC Portal", body="Email from the site works. / Email sa stranice radi.",
                     from_email=settings.DEFAULT_FROM_EMAIL, to=[to], connection=conn).send(fail_silently=False)
    finally:
        conn.close()
    return mode_label(m)


def rate_per_minute():
    return max(float(getattr(settings, "EMAIL_RATE_PER_MINUTE", 30) or 30), 1)


def _plain(html):
    text = re.sub(r"<br\s*/?>", "\n", html or "")
    text = re.sub(r"</p>\s*", "\n\n", text)
    return unescape(re.sub(r"<[^>]+>", "", text)).strip()


log = logging.getLogger("donacije.mailer")


def statement_subject(d):
    return f"Potvrda o donacijama / Contribution statement {d['year']} – {d['org']['name']}"


def statement_body(d):
    """The short letter that goes with the PDF (sent by the site, or opened in Mail on the computer)."""
    o, year = d["org"], d["year"]
    signer = d.get("signer")
    contact = " · ".join(x for x in (o["phone"], o["email"], o["web"]) if x)
    return (f"Esselamu alejkum / Assalamu alaikum {d['greeting']},\n\n"
            f"U prilogu je Vaša godišnja potvrda o donacijama za {year}. godinu (PDF).\n"
            f"Attached is your {year} annual contribution statement (PDF) for your tax records.\n\n"
            f"Ukupno / Total: {money(d['cash'])}\n"
            f"Porezno odbitno / Tax-deductible: {money(d['ded'])}\n\n"
            f"{_plain(d['closing'])}\n\n"
            f"{(signer.name + (', ' + signer.title if signer.title else '')) if signer else ''}\n{o['name']}\n{contact}").strip() + "\n"


def statement_message(d, to):
    """The email (with the PDF attached) for one statement dict from docs.statement."""
    o = d["org"]
    msg = EmailMessage(
        subject=statement_subject(d),
        body=statement_body(d), from_email=settings.DEFAULT_FROM_EMAIL, to=to,
        reply_to=[o["email"]] if o.get("email") else None)
    msg.attach(pdf.filename(d), pdf.statement_pdf([d]), "application/pdf")
    return msg


def send_statement(household, year, signer=None, user=None, connection=None, log_activity=True):
    """Emails the statement to the household's addresses. Returns the addresses it went to.
    Raises ValueError when there is nothing to send or nobody to send it to."""
    to = household.emails()
    if not to:
        raise ValueError("no_email")
    d = docs.statement(household, year, signer)
    if not d["donations"]:
        raise ValueError("no_donations")
    msg = statement_message(d, to)
    own = connection is None
    if own:
        connection, _m = open_connection()
    msg.connection = connection
    try:
        msg.send(fail_silently=False)
    finally:
        if own:
            connection.close()
    StatementSent.objects.create(household=household, year=year, how="email", by=user)
    if log_activity:
        Activity.log(user, "statement_email", household.code, f"{year} · {', '.join(to)}"[:400])
    return to


def send_receipt(donation, user=None):
    """Emails one receipt (PDF attached) to the household's addresses. Returns the addresses it went to.
    Raises ValueError("void") for a void receipt and ValueError("no_email") when nobody has an email."""
    if donation.is_void:
        raise ValueError("void")
    to, subject, body = docs.receipt_letter(donation)
    if not to:
        raise ValueError("no_email")
    ctx = docs.receipt(donation)
    o = ctx["org"]
    msg = EmailMessage(subject=subject, body=body, from_email=settings.DEFAULT_FROM_EMAIL, to=to,
                       reply_to=[o["email"]] if o.get("email") else None)
    msg.attach(pdf.receipt_filename(ctx), pdf.receipt_pdf(ctx), "application/pdf")
    connection, _m = open_connection()
    msg.connection = connection
    try:
        msg.send(fail_silently=False)
    finally:
        connection.close()
    Activity.log(user, "receipt_email", f"#{donation.key}", ", ".join(to)[:400])
    return to


# --- "Email all" ------------------------------------------------------------------------------

def households_with_email(year):
    """{household_id: [emails]} for households that gave in `year` and have someone with an email."""
    hids = set(Donation.objects.filter(status="active", date__year=year, household__isnull=False)
               .values_list("household", flat=True))
    out = {}
    for hid, e1, e2 in HouseholdMember.objects.filter(household__in=hids, end_date__isnull=True, person__is_deceased=False,
                                                      household__merged_into__isnull=True).values_list(
            "household_id", "person__email", "person__email2"):
        for e in (e1, e2):
            if e and e.strip() and e.lower() not in [x.lower() for x in out.setdefault(hid, [])]:
                out[hid].append(e.strip())
    return {k: v for k, v in out.items() if v}


def batch_preview(year):
    """How many would get an email now, and how many of them already got one for this year."""
    hs = households_with_email(year)
    already = set(StatementSent.objects.filter(year=year, how="email", household__in=hs.keys())
                  .values_list("household", flat=True))
    return {"with_email": len(hs), "already": len(already), "new": len(hs) - len(already)}


def start_batch(year, signer=None, user=None, resend=False):
    """Queues one email per household. The sender loop sends them (see process_batches)."""
    if StatementBatch.objects.filter(year=year, status__in=["queued", "sending"]).exists():
        raise ValueError("running")
    hs = households_with_email(year)
    if not resend:
        done = set(StatementSent.objects.filter(year=year, how="email").values_list("household", flat=True))
        hs = {k: v for k, v in hs.items() if k not in done}
    if not hs:
        raise ValueError("nobody")
    batch = StatementBatch.objects.create(year=year, signer=signer, by=user)
    StatementEmail.objects.bulk_create([StatementEmail(batch=batch, household_id=hid, to=", ".join(to)[:300])
                                        for hid, to in sorted(hs.items())])
    total = Donation.objects.filter(status="active", date__year=year, household__in=hs.keys()).aggregate(t=Sum("total"))["t"]
    Activity.log(user, "statements_email_all", str(year), f"{len(hs)} households · {total or 0}")
    if settings.SEND_INLINE:      # tests: send right away
        process_batches()
    return batch


def stop_batch(batch, user=None):
    if batch.running:
        batch.status = StatementBatch.Status.STOPPED
        batch.finished_at = timezone.now()
        batch.note = "stopped"
        batch.save(update_fields=["status", "finished_at", "note"])
        Activity.log(user, "statements_email_stop", str(batch.year), str(batch.counts()))


def _claim(batch):
    """Takes the next waiting email of the batch (safe if two processes run at once)."""
    for item in batch.emails.filter(status="queued").order_by("id")[:5]:
        if StatementEmail.objects.filter(pk=item.pk, status="queued").update(status="sending", claimed_at=timezone.now()):
            item.status = "sending"
            return item
    return None


def process_batches(max_seconds=None):
    """Sends waiting statements, about EMAIL_RATE_PER_MINUTE a minute. Called by the sender loop every few seconds."""
    if not StatementBatch.objects.filter(status__in=["queued", "sending"]).exists():
        return 0
    # an email that was being sent when the server restarted goes back in line
    StatementEmail.objects.filter(status="sending", claimed_at__lt=timezone.now() - dt.timedelta(minutes=10)).update(status="queued")
    if not ready():
        return 0
    started = time.monotonic()
    pause = 0 if settings.SEND_INLINE else 60.0 / rate_per_minute()
    sent = 0
    conn = None
    try:
        for batch in StatementBatch.objects.filter(status__in=["queued", "sending"]).order_by("created_at"):
            if batch.status == "queued":
                StatementBatch.objects.filter(pk=batch.pk, status="queued").update(status="sending")
            while True:
                if max_seconds and time.monotonic() - started > max_seconds:
                    return sent
                if StatementBatch.objects.filter(pk=batch.pk, status="stopped").exists():
                    break
                item = _claim(batch)
                if not item:
                    if not batch.emails.filter(status="sending").exists():
                        StatementBatch.objects.filter(pk=batch.pk, status="sending").update(status="done", finished_at=timezone.now())
                    break
                try:
                    if conn is None:
                        conn, _m = open_connection()
                    to = send_statement(item.household, batch.year, batch.signer, batch.by, connection=conn, log_activity=False)
                except ValueError as e:
                    item.status, item.error = "skipped", str(e)
                except smtplib.SMTPAuthenticationError as e:
                    # wrong password / app password: every email would fail, so stop and say why
                    StatementEmail.objects.filter(pk=item.pk).update(status="queued")
                    StatementBatch.objects.filter(pk=batch.pk).update(
                        status="stopped", finished_at=timezone.now(), note=f"Email login refused: {e}"[:300])
                    log.error("Statement emails stopped: %s", e)
                    return sent
                except smtplib.SMTPServerDisconnected as e:
                    # the connection dropped (servers close idle or long sessions): reconnect and try this one again
                    StatementEmail.objects.filter(pk=item.pk).update(status="queued")
                    try:
                        conn.close()
                    except Exception:
                        pass
                    conn = None
                    if "Could not connect" in str(e):     # cannot reach the server at all: stop and say why
                        StatementBatch.objects.filter(pk=batch.pk).update(
                            status="stopped", finished_at=timezone.now(), note=str(e)[:300])
                        return sent
                    continue
                except Exception as e:       # one bad address must not stop the rest
                    item.status, item.error = "failed", f"{type(e).__name__}: {e}"[:300]
                    log.warning("Statement email to %s failed: %s", item.household_id, e)
                else:
                    item.status, item.to, item.sent_at = "sent", ", ".join(to)[:300], timezone.now()
                    sent += 1
                item.save(update_fields=["status", "error", "to", "sent_at"])
                if pause:
                    time.sleep(pause)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return sent
