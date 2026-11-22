"""Shrink uploaded pictures for MMS (Twilio recommends about 600 KB; hard limit 5 MB)."""
import io
from django.utils.translation import gettext as _

from PIL import Image, ImageOps

from ..models import MediaFile

TARGET_BYTES = 600 * 1024
MAX_SIDE = 1600
ALLOWED = {"JPEG": "image/jpeg", "PNG": "image/png", "GIF": "image/gif", "MPO": "image/jpeg", "WEBP": "image/jpeg"}


class MediaError(ValueError):
    pass


def save_upload(upload):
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
    if fmt == "GIF" and len(raw) <= TARGET_BYTES:
        data, ctype = raw, "image/gif"
        width, height = img.size
    else:
        img = ImageOps.exif_transpose(img)
        if img.mode not in ("RGB", "L"):
            background = Image.new("RGB", img.size, (255, 255, 255))
            rgba = img.convert("RGBA")
            background.paste(rgba, mask=rgba.split()[-1])
            img = background
        img.thumbnail((MAX_SIDE, MAX_SIDE))
        data = b""
        for quality in (85, 78, 70, 62, 55, 48):
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=quality, optimize=True, progressive=True)
            data = buf.getvalue()
            if len(data) <= TARGET_BYTES:
                break
        while len(data) > TARGET_BYTES and max(img.size) > 600:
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
