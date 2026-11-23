"""Shrink uploaded pictures for MMS (Twilio recommends about 600 KB; hard limit 5 MB)."""
import io
from django.utils.translation import gettext as _

from PIL import Image, ImageOps

from ..models import MediaFile

TARGET_BYTES = 600 * 1024          # one picture: Twilio's suggested size
TOTAL_BYTES = 1500 * 1024          # several pictures together stay around 1.5 MB (Twilio's hard limit is 5 MB)
MAX_SIDE = 1600
MAX_UPLOAD_BYTES = 20 * 1024 * 1024


def target_for(count):
    """Bytes allowed per picture when a message has `count` pictures."""
    return min(TARGET_BYTES, TOTAL_BYTES // max(count, 1))
ALLOWED = {"JPEG": "image/jpeg", "PNG": "image/png", "GIF": "image/gif", "MPO": "image/jpeg", "WEBP": "image/jpeg"}


class MediaError(ValueError):
    pass


def save_upload(upload, target_bytes=TARGET_BYTES):
    if getattr(upload, "size", 0) > MAX_UPLOAD_BYTES:
        raise MediaError(_("That picture is too large (over 20 MB)."))
    raw = upload.read()
    try:
        img = Image.open(io.BytesIO(raw))
        fmt = img.format
        img.load()
    except Exception:
        raise MediaError(_("That file isn't a picture. Use JPG, PNG or GIF."))
    if fmt not in ALLOWED:
        raise MediaError(_("Use a JPG, PNG or GIF picture."))

    # Small GIFs keep their animation; everything else becomes an optimized JPEG.
    max_side = MAX_SIDE if target_bytes >= TARGET_BYTES else 1280
    if fmt == "GIF" and len(raw) <= target_bytes:
        data, ctype = raw, "image/gif"
        width, height = img.size
    else:
        img = ImageOps.exif_transpose(img)
        if img.mode not in ("RGB", "L"):
            background = Image.new("RGB", img.size, (255, 255, 255))
            rgba = img.convert("RGBA")
            background.paste(rgba, mask=rgba.split()[-1])
            img = background
        img.thumbnail((max_side, max_side))
        data = b""
        for quality in (85, 78, 70, 62, 55, 48):
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=quality, optimize=True, progressive=True)
            data = buf.getvalue()
            if len(data) <= target_bytes:
                break
        while len(data) > target_bytes and max(img.size) > 500:
            img.thumbnail((int(img.size[0] * 0.8), int(img.size[1] * 0.8)))
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=60, optimize=True)
            data = buf.getvalue()
        ctype = "image/jpeg"
        width, height = img.size

    return MediaFile.objects.create(
        content_type=ctype,
        data=data,
        size=len(data),
        width=width,
        height=height,
        original_name=getattr(upload, "name", "")[:200],
        original_size=len(raw),
    )
