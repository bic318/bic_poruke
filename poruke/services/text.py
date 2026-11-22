"""
Message text helpers: STOP line, placeholders, transliteration and SMS counting.

The same rules are mirrored in static/poruke/compose.js for the live counter;
the server-side numbers here are the ones that count.
"""
import math
import re
import unicodedata
from dataclasses import dataclass

# GSM 03.38 basic character set (1 unit each) and extension table (2 units each).
GSM_BASIC = set(
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
    "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà"
)
GSM_EXT = set("^{}\\[~]|€")

TRANSLIT = {
    "č": "c", "ć": "c", "Č": "C", "Ć": "C",
    "š": "s", "Š": "S", "ž": "z", "Ž": "Z",
    "đ": "dj", "Đ": "Dj",
    "‘": "'", "’": "'", "‚": "'", "“": '"', "”": '"', "„": '"',
    "–": "-", "—": "-", "…": "...", " ": " ",
}

STOP_PATTERNS = [
    re.compile(r"\s*(reply\s+)?stop\s+(to\s+)?(opt[\s-]*out|unsubscribe|end)[.!]?\s*$", re.I),
    re.compile(r"\s*odgovorite\s+stop\s+za\s+odjavu[.!]?\s*$", re.I),
]

PLACEHOLDER_NAME_ALLOWANCE = "X" * 10  # {ime} is counted as 10 letters


def ascii_fold(value):
    """'Hodžić' -> 'Hodzic'. Used for search and sorting."""
    value = (value or "").replace("đ", "dj").replace("Đ", "Dj")
    return "".join(c for c in unicodedata.normalize("NFD", value) if unicodedata.category(c) != "Mn")


def transliterate(text):
    return "".join(TRANSLIT.get(ch, ch) for ch in text)


def strip_stop_line(body):
    """Remove a STOP line the admin typed at the end. Returns (text, removed?)."""
    original = body.rstrip()
    text = original
    for pattern in STOP_PATTERNS:
        text = pattern.sub("", text)
    text = text.rstrip()
    return text, text != original


def with_footer(body, footer):
    """The message as sent: the admin's text, then the STOP line exactly once."""
    text, _ = strip_stop_line(body)
    return f"{text}\n{footer}" if text else footer


def render(body, contact=None, list_name="", org_name="STLIC"):
    first = (contact.first_name if contact else "") or ""
    out = body.replace("{ime}", first).replace("{org}", org_name).replace("{lista}", list_name)
    # "Selam !" -> "Selam!" when a contact has no first name
    return re.sub(r"\s+([!,.?])", r"\1", out) if not first else out


@dataclass
class SegmentInfo:
    gsm: bool
    units: int
    segments: int
    single_limit: int
    part_limit: int

    @property
    def capacity(self):
        return self.single_limit if self.segments == 1 else self.segments * self.part_limit

    @property
    def left(self):
        return self.capacity - self.units


def count_segments(text):
    gsm = True
    units = 0
    for ch in text:
        if ch in GSM_BASIC:
            units += 1
        elif ch in GSM_EXT:
            units += 2
        else:
            gsm = False
            break
    if not gsm:
        # UCS-2: count UTF-16 code units (emoji take 2)
        units = len(text.encode("utf-16-le")) // 2
    single, part = (160, 153) if gsm else (70, 67)
    segments = 1 if units <= single else math.ceil(units / part)
    return SegmentInfo(gsm=gsm, units=units, segments=segments, single_limit=single, part_limit=part)


def prepare_for_sending(text, do_transliterate=True):
    return transliterate(text) if do_transliterate else text


def estimate(body, footer, do_transliterate=True, org_name="STLIC", list_name="Announcements"):
    """Count for the compose screen, with {ime} counted as 10 letters."""
    full = with_footer(body, footer)
    full = full.replace("{ime}", PLACEHOLDER_NAME_ALLOWANCE).replace("{org}", org_name).replace("{lista}", list_name)
    return count_segments(prepare_for_sending(full, do_transliterate))
