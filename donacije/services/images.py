"""Signature pictures: remove the paper background and trim to the ink, so the signature prints
cleanly above the line on receipts and tax statements."""
import base64
import io
import re


def transparent_signature(data_url):
    """data:image/...;base64,... -> PNG data URL with a see-through background. Returns the input unchanged on any problem."""
    try:
        from PIL import Image, ImageOps

        m = re.match(r"^data:image/[\w.+-]+;base64,(.+)$", data_url or "", re.S)
        if not m:
            return data_url
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(base64.b64decode(m.group(1)))))
        img = img.convert("RGBA")
        if max(img.size) > 1400:
            img.thumbnail((1400, 1400))
        gray = img.convert("L")
        hist = gray.histogram()
        total = sum(hist)
        # paper colour = the brightness that 80% of pixels are darker than or equal to (most of the photo is paper)
        acc, paper = 0, 255
        for v in range(256):
            acc += hist[v]
            if acc >= total * 0.8:
                paper = v
                break
        hi = max(60, paper - 25)        # lighter than this -> fully transparent
        lo = max(0, hi - 90)            # darker than this -> fully solid ink
        alpha = gray.point(lambda v: 0 if v >= hi else (255 if v <= lo else int((hi - v) * 255 / (hi - lo))))
        old_alpha = img.getchannel("A")
        from PIL import ImageChops

        alpha = ImageChops.multiply(alpha, old_alpha)
        ink = Image.new("RGBA", img.size, (20, 24, 40, 0))       # dark blue-black ink
        ink.putalpha(alpha)
        box = alpha.point(lambda v: 255 if v > 40 else 0).getbbox()
        if box:
            pad = 6
            box = (max(0, box[0] - pad), max(0, box[1] - pad), min(img.width, box[2] + pad), min(img.height, box[3] + pad))
            ink = ink.crop(box)
        out = io.BytesIO()
        ink.save(out, format="PNG", optimize=True)
        return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode()
    except Exception:  # noqa: BLE001 - keep the original picture if anything goes wrong
        return data_url
