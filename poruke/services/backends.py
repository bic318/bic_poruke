"""
Sending backends.

console – simulation: nothing leaves the app; messages are marked delivered.
twilio  – real texts through the Twilio Messaging Service.
"""
import logging
import secrets
from dataclasses import dataclass

from django.conf import settings

log = logging.getLogger("poruke.sms")


@dataclass
class SendResult:
    ok: bool
    sid: str = ""
    status: str = "sent"  # sent | delivered | failed | unknown
    error_code: str = ""
    error_message: str = ""


class ConsoleBackend:
    name = "console"
    live = False

    def send(self, to, body, media_urls=None):
        pics = f" [{len(media_urls)} picture(s): {', '.join(media_urls)}]" if media_urls else ""
        log.info("SIMULATED SMS to %s%s:\n%s", to, pics, body)
        return SendResult(ok=True, sid="SIM" + secrets.token_hex(16), status="delivered")


class TwilioBackend:
    name = "twilio"
    live = True

    def __init__(self):
        from twilio.http.http_client import TwilioHttpClient
        from twilio.rest import Client

        if not (settings.TWILIO_ACCOUNT_SID and settings.TWILIO_AUTH_TOKEN and settings.TWILIO_MESSAGING_SERVICE_SID):
            raise RuntimeError("TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN and TWILIO_MESSAGING_SERVICE_SID must be set.")
        # A timeout, so one slow answer from Twilio can't hold up the whole send
        self.client = Client(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN,
                             http_client=TwilioHttpClient(timeout=30))

    def send(self, to, body, media_urls=None):
        import requests
        from twilio.base.exceptions import TwilioRestException

        kwargs = {
            "to": to,
            "body": body,
            "messaging_service_sid": settings.TWILIO_MESSAGING_SERVICE_SID,
            "status_callback": settings.PUBLIC_BASE_URL + "/twilio/status/",
        }
        if media_urls:
            kwargs["media_url"] = list(media_urls)  # one MMS, up to 10 pictures
        try:
            msg = self.client.messages.create(**kwargs)
        except TwilioRestException as exc:
            log.warning("Twilio error %s for %s: %s", exc.code, to, exc.msg)
            return SendResult(ok=False, status="failed", error_code=str(exc.code or ""), error_message=str(exc.msg)[:200])
        except requests.exceptions.ReadTimeout:
            # Twilio got the request but didn't answer in time: it may have gone out, so never resend it
            log.warning("Twilio timeout for %s", to)
            return SendResult(ok=False, status="unknown", error_message="Twilio did not answer in time")
        except requests.exceptions.RequestException as exc:
            # Couldn't reach Twilio at all (connection refused, DNS, connect timeout): the text did not go out
            log.warning("Network error for %s: %s", to, exc)
            return SendResult(ok=False, status="failed", error_message=f"Network error: {exc.__class__.__name__}")
        return SendResult(ok=True, sid=msg.sid, status="sent")


_backend = None


def get_backend():
    global _backend
    if _backend is None or _backend.name != settings.SMS_BACKEND:
        _backend = TwilioBackend() if settings.SMS_BACKEND == "twilio" else ConsoleBackend()
    return _backend


def is_live():
    return settings.SMS_BACKEND == "twilio"
