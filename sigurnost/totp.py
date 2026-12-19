"""Time-based one-time codes (RFC 6238), the 6-digit codes shown by Google Authenticator,
Microsoft Authenticator, 1Password and similar apps. No outside service is involved."""
import base64
import hashlib
import hmac
import secrets
import struct
import time

STEP = 30
DIGITS = 6


def new_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _key(secret):
    s = secret.strip().replace(" ", "").upper()
    return base64.b32decode(s + "=" * (-len(s) % 8))


def code_at(secret, step):
    mac = hmac.new(_key(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    o = mac[-1] & 0x0F
    n = (struct.unpack(">I", mac[o:o + 4])[0] & 0x7FFFFFFF) % (10 ** DIGITS)
    return str(n).zfill(DIGITS)


def now_step(t=None):
    return int((time.time() if t is None else t) // STEP)


def verify(secret, code, last_step=0, t=None, window=1):
    """The step the code belongs to (allowing one step of clock drift), or None.
    A code at or before last_step is refused, so a code can't be used twice."""
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(code) != DIGITS:
        return None
    cur = now_step(t)
    for step in range(cur - window, cur + window + 1):
        if step > last_step and hmac.compare_digest(code_at(secret, step), code):
            return step
    return None


def otpauth_uri(secret, account, issuer="BIC Portal"):
    from urllib.parse import quote

    return f"otpauth://totp/{quote(issuer)}:{quote(account)}?secret={secret}&issuer={quote(issuer)}&algorithm=SHA1&digits={DIGITS}&period={STEP}"


def new_recovery_codes(n=10):
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    return ["".join(secrets.choice(alphabet) for _ in range(4)) + "-" + "".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(n)]


def hash_code(code):
    c = "".join(ch for ch in str(code).lower() if ch.isalnum())
    return hashlib.sha256(("bic-recovery:" + c).encode()).hexdigest()
