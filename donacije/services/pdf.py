"""Tax statement as a PDF, laid out like the printed version (print_statement.html).

Pure Python (ReportLab) so it runs on Render without system libraries.
The font (Source Sans 3, SIL Open Font License) lives in donacije/fonts.
"""
import base64
import io
import re
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (BaseDocTemplate, Flowable, Frame, Image, KeepTogether, PageBreak, PageTemplate, Paragraph, Spacer,
                                Table, TableStyle)
from xml.sax.saxutils import escape

from .docs import money

FONTS = Path(__file__).resolve().parent.parent / "fonts"
DARK = colors.HexColor("#0B3D2A")
TINT = colors.HexColor("#EEF3F0")
LINE = colors.HexColor("#DDE3DF")
BOX = colors.HexColor("#9AA59F")
GREY = colors.HexColor("#555555")
PX = 0.75          # 1 CSS px in points

_fonts_ready = False


def _fonts():
    global _fonts_ready
    if _fonts_ready:
        return
    for name, f in (("SS", "Regular"), ("SS-Semi", "Semibold"), ("SS-Bold", "Bold"), ("SS-It", "It")):
        pdfmetrics.registerFont(TTFont(name, str(FONTS / f"SourceSans3-{f}.ttf")))
    pdfmetrics.registerFontFamily("SS", normal="SS", bold="SS-Bold", italic="SS-It", boldItalic="SS-Bold")
    _fonts_ready = True


def _style(name, size=12, font="SS", **kw):
    return ParagraphStyle(name, fontName=font, fontSize=size * PX, leading=size * PX * 1.4, textColor=colors.HexColor("#111111"), **kw)


def image_source(src):
    """A data: URL (logo, seal, signature) or a /static/ path → bytes or a file path, or None."""
    if not src:
        return None
    try:
        if src.startswith("data:"):
            return base64.b64decode(src.split(",", 1)[1])
        from django.conf import settings
        from django.contrib.staticfiles import finders

        from django.contrib.staticfiles.storage import staticfiles_storage

        rel = src.split(settings.STATIC_URL, 1)[-1].lstrip("/")
        for cand in (rel, re.sub(r"\.[0-9a-f]{12}(\.\w+)$", r"\1", rel)):     # also the un-hashed name
            path = finders.find(cand)
            if not path:
                try:
                    path = staticfiles_storage.path(cand)
                    path = path if Path(path).exists() else None
                except Exception:
                    path = None
            if path:
                return str(path)
        return None
    except Exception:       # a broken picture must not stop the statement
        return None


def _img(src, max_w, max_h):
    data = image_source(src)
    if not data:
        return None
    fresh = (lambda: io.BytesIO(data)) if isinstance(data, bytes) else (lambda: data)
    try:
        w, h = ImageReader(fresh()).getSize()
    except Exception:
        return None
    k = min(max_w / w, max_h / h)
    return Image(fresh(), width=w * k, height=h * k, hAlign="LEFT")


def _html_paragraphs(html, style):
    """The intro/closing texts are stored as <p>…<br>…</p>; ReportLab wants one Paragraph each."""
    out = []
    for part in re.split(r"</p>\s*", html or ""):
        part = re.sub(r"<p>", "", part).strip()
        if part:
            out.append(Paragraph(re.sub(r"<br\s*/?>", "<br/>", part), style))
    return out


class _LazyStory(list):
    """The story for many statements, made one statement at a time while ReportLab lays out the pages,
    so a PDF of every household's statement doesn't hold them all in memory at once."""

    def __init__(self, make, items):
        super().__init__()
        self.make, self.items, self.i = make, iter(items), 0

    def __len__(self):
        while super().__len__() < 4:
            x = next(self.items, None)
            if x is None:
                break
            self.extend(self.make(x, self.i))
            self.i += 1
        return super().__len__()


def statement_pdf(statements):
    """One PDF for one or more statements (the dicts from docs.statement, a list or an iterator), each on new pages."""
    _fonts()
    statements = iter(statements)
    first = next(statements, None)
    if first is None:
        return b""
    import itertools

    statements = itertools.chain([first], statements)
    buf = io.BytesIO()
    side, top, bottom = 0.6 * inch, 0.55 * inch, 0.9 * inch
    doc = BaseDocTemplate(buf, pagesize=letter, leftMargin=side, rightMargin=side, topMargin=top, bottomMargin=bottom,
                          title=f"Godišnja potvrda / Contribution statement {first['year']}", author=first["org"]["name"])
    width = letter[0] - 2 * side
    state = {"foot": ""}

    def footer(canvas, _doc):
        canvas.saveState()
        y = 0.4 * inch
        canvas.setStrokeColor(LINE)
        canvas.setLineWidth(0.75)
        canvas.line(side, y + 14, letter[0] - side, y + 14)
        canvas.setFont("SS", 10.5 * PX)
        canvas.setFillColor(colors.HexColor("#666666"))
        canvas.drawCentredString(letter[0] / 2, y + 3, state["foot"])
        canvas.restoreState()

    doc.addPageTemplates([PageTemplate(id="p", frames=[Frame(side, bottom, width, letter[1] - top - bottom, 0, 0, 0, 0)],
                                       onPageEnd=footer)])

    body = _style("body", 12)
    small = _style("small", 11.5)
    grey = ParagraphStyle("grey", parent=body, textColor=GREY)
    def make(x, i):
        out = [PageBreak()] if i else []
        out.append(_FooterText(state, f"{x['org']['name']} · EIN {x['org']['ein']} · {x['org']['web']} · "
                                      "Sačuvajte ovu potvrdu / Keep this statement for your tax records."))
        return out + _statement(x, width, body, small, grey)

    doc.build(_LazyStory(make, statements))
    return buf.getvalue()


class _FooterText(Flowable):
    """Zero-height marker that sets the footer text for the pages of the next statement."""

    def __init__(self, state, text):
        super().__init__()
        self.state, self.text = state, text

    def wrap(self, *_a):
        return 0, 0

    def draw(self):
        self.state["foot"] = self.text


def _statement(x, width, body, small, grey):
    o, h, year = x["org"], x["h"], x["year"]
    out = []

    out.append(_header(o, width, body, grey, "GODIŠNJA POTVRDA", "Annual contribution statement"))

    # donor box | year/period/ID
    donor = [Paragraph("<font name='SS-Bold' size='8.25' color='#555555'>DONATOR / DONOR</font>", body),
             Paragraph(f"<b>{escape(h.name)}</b>", body)] + [Paragraph(escape(a), body) for a in h.address_lines]
    dbox = Table([[donor]], colWidths=[3.2 * inch])
    dbox.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.75, BOX), ("LEFTPADDING", (0, 0), (-1, -1), 9),
                              ("RIGHTPADDING", (0, 0), (-1, -1), 9), ("TOPPADDING", (0, 0), (-1, -1), 6),
                              ("BOTTOMPADDING", (0, 0), (-1, -1), 7)]))
    meta = Table([[Paragraph("<b>Godina / Tax year</b>", body), Paragraph(f"<b>{year}</b>", body)],
                  [Paragraph("<b>Period</b>", body), Paragraph(f"01/01/{year} – 12/31/{year}", body)],
                  [Paragraph("<b>ID</b>", body), Paragraph(escape(h.code), body)]], colWidths=[1.25 * inch, 1.75 * inch])
    meta.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.75, BOX), ("BACKGROUND", (0, 0), (0, -1), TINT),
                              ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                              ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7)]))
    meta.hAlign = "RIGHT"
    out += [Spacer(0, 18 * PX), _grid([[dbox, meta]], [width - 3 * inch, 3 * inch], valign="TOP", align_right=1)]

    out += [Spacer(0, 16 * PX), Paragraph(f"Poštovani / Dear {escape(x['greeting'])},", body), Spacer(0, 6 * PX)]
    out += _spaced(_html_paragraphs(x["intro"], body))

    # donations grouped by fund
    head = ["Broj / No.", "Datum / Date", "Način / Method", "Napomena / Note", "Iznos / Amount"]
    th = ParagraphStyle("th", parent=body, fontName="SS-Semi", fontSize=11.5 * PX, textColor=colors.white)
    thr = ParagraphStyle("thr", parent=th, alignment=TA_RIGHT)
    rows = [[Paragraph(c, thr if j == 4 else th) for j, c in enumerate(head)]]
    num = ParagraphStyle("num", parent=body, alignment=TA_RIGHT)
    cmds = [("BACKGROUND", (0, 0), (-1, 0), DARK), ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
            ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, 0), 4), ("BOTTOMPADDING", (0, 0), (-1, 0), 5)]
    grp_style = ParagraphStyle("grp", parent=body, fontName="SS-Bold", textColor=DARK)
    sub_style = ParagraphStyle("sub", parent=body, fontName="SS-Semi", alignment=TA_RIGHT, textColor=colors.HexColor("#444444"))
    sub_num = ParagraphStyle("subn", parent=num, fontName="SS-Semi")
    for grp in x["groups"]:
        r = len(rows)
        rows.append([Paragraph(escape(grp["name"]) + ("" if grp["deductible"] else " *"), grp_style), "", "", "", ""])
        cmds += [("SPAN", (0, r), (-1, r)), ("BACKGROUND", (0, r), (-1, r), TINT),
                 ("LINEBELOW", (0, r), (-1, r), 0.75, colors.HexColor("#C9D6CF")), ("TOPPADDING", (0, r), (-1, r), 4),
                 ("NOSPLIT", (0, r), (-1, r + 1))]      # a fund heading never ends a page alone
        for g in grp["rows"]:
            donation = g["donation"]
            amount = "non-cash" if g["in_kind"] else money(g["amount"])
            rows.append([Paragraph(escape(donation.receipt_no), body), Paragraph(f"{donation.date:%m/%d/%Y}", body),
                         Paragraph(escape(str(donation.method or "")), body), Paragraph(escape(g["note"] or ""), body),
                         Paragraph(amount, num)])
            cmds.append(("LINEBELOW", (0, len(rows) - 1), (-1, len(rows) - 1), 0.75, LINE))
        r = len(rows)
        rows.append([Paragraph(f"{escape(grp['name'])} – ukupno / subtotal ({len(grp['rows'])})", sub_style), "", "", "",
                     Paragraph(money(grp["total"]), sub_num)])
        cmds += [("SPAN", (0, r), (3, r)), ("LINEBELOW", (0, r), (-1, r), 0.75, BOX), ("NOSPLIT", (0, r - 1), (-1, r))]
    r = len(rows)
    tot = ParagraphStyle("tot", parent=body, fontName="SS-Bold", fontSize=14 * PX, leading=14 * PX * 1.4)
    rows.append([Paragraph("Ukupno / Total", tot), "", "", "", Paragraph(money(x["cash"]), ParagraphStyle("totn", parent=tot, alignment=TA_RIGHT))])
    cmds += [("SPAN", (0, r), (3, r)), ("LINEABOVE", (0, r), (-1, r), 1.5, DARK), ("TOPPADDING", (0, r), (-1, r), 5)]
    items = Table(rows, colWidths=[0.95 * inch, 0.95 * inch, 1.25 * inch, None, 1.15 * inch], repeatRows=1)
    items.setStyle(TableStyle(cmds))
    out += [Spacer(0, 18 * PX), items]

    # summary box
    srows = [("Ukupno uplaćeno / Total given", money(x["cash"]))]
    if x["nonded"]:
        srows.append(("Nije odbitno* / Not deductible*", "−" + money(x["nonded"])))
    if x["goods"]:
        srows.append(("Primljena roba/usluge / Goods received", "−" + money(x["goods"])))
    srows.append(("Porezno odbitno / Tax-deductible", money(x["ded"])))
    last = ParagraphStyle("sl", parent=body, fontName="SS-Bold")
    sbox = Table([[Paragraph(a, last if k == len(srows) - 1 else body),
                   Paragraph(b, ParagraphStyle("sr", parent=last if k == len(srows) - 1 else body, alignment=TA_RIGHT))]
                  for k, (a, b) in enumerate(srows)], colWidths=[2.45 * inch, 1.15 * inch])
    sbox.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.75, BOX), ("LINEBELOW", (0, 0), (-1, -2), 0.75, colors.HexColor("#E4E9E6")),
                              ("BACKGROUND", (0, -1), (-1, -1), TINT), ("LEFTPADDING", (0, 0), (-1, -1), 7),
                              ("RIGHTPADDING", (0, 0), (-1, -1), 7), ("TOPPADDING", (0, 0), (-1, -1), 2),
                              ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    sbox.hAlign = "RIGHT"
    out += [Spacer(0, 14 * PX), sbox]
    if x["inkind"]:
        out += [Spacer(0, 8), Paragraph("Nenovčane donacije su navedene bez vrijednosti. / "
                                        f"{x['inkind']} non-cash donation(s) listed without a value; the donor determines their value.", small)]

    # thanks, signature, seal – kept together so the signature never sits alone on a page
    end = [Spacer(0, 18 * PX)]
    goods = Table([[Paragraph(x["no_goods"], ParagraphStyle("g", parent=small, textColor=colors.HexColor("#333333")))]], colWidths=[width])
    goods.setStyle(TableStyle([("LINEABOVE", (0, 0), (-1, -1), 0.75, LINE), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                               ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 6),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    end += [goods] + _spaced(_html_paragraphs(x["closing"], body))
    end += [Spacer(0, 26 * PX), _signature(o, x.get("signer"), width, body)]
    out.append(KeepTogether(end))
    return out


def _header(o, width, body, grey, title_text, sub_text):
    """Logo and organization on the left, document title on the right (as on the printed pages)."""
    org_lines = [f"<font name='SS-Bold' size='{17 * PX}'>{escape(o['name'])}</font>"] + [escape(a) for a in o["address"]]
    phones = " · ".join(p for p in (o["phone"], o["phone2"]) if p)
    if phones:
        org_lines.append(escape(phones))
    contact = " · ".join(p for p in (o["email"], o["web"]) if p)
    if contact:
        org_lines.append(escape(contact))
    org_p = Paragraph("<br/>".join(org_lines), ParagraphStyle("org", parent=body, leading=12 * PX * 1.45))
    logo = _img(o.get("logo"), 72 * PX, 72 * PX)
    left = Table([[logo, org_p]] if logo else [[org_p]], colWidths=[72 * PX + 14 * PX, None] if logo else None)
    left.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                              ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0),
                              ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
    title = [Paragraph(title_text, ParagraphStyle("t", parent=body, fontName="SS-Bold", fontSize=20 * PX,
                                                  leading=24 * PX, textColor=DARK, alignment=TA_RIGHT)),
             Paragraph(sub_text, ParagraphStyle("ts", parent=grey, alignment=TA_RIGHT))]
    if o["ein"]:
        title.append(Paragraph(f"EIN {escape(o['ein'])}", ParagraphStyle("te", parent=grey, alignment=TA_RIGHT)))
    return _grid([[left, title]], [width * 0.62, width * 0.38])


def _signature(o, signer, width, body):
    """Signature image, line with name and title, and the seal on the right."""
    sig_cell = []
    sig = _img(getattr(signer, "signature", ""), 3 * inch, 65 * PX) if signer else None
    if sig:
        sig_cell += [sig, Spacer(0, 6 * PX)]
    who = escape(signer.name) + (f", {escape(signer.title)}" if signer and signer.title else "") if signer else ""
    line = Table([[Paragraph(f"{who}<br/>{escape(o['name'])}", body)]], colWidths=[2.9 * inch])
    line.setStyle(TableStyle([("LINEABOVE", (0, 0), (-1, -1), 0.75, colors.HexColor("#333333")),
                              ("LEFTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 3)]))
    sig_cell.append(line)
    seal = _img(o.get("seal"), 1.15 * inch, 1.15 * inch)
    return _grid([[sig_cell, seal or ""]], [width - 1.3 * inch, 1.3 * inch], valign="BOTTOM", align_right=1)


def _box(flowables, w, pad=(9, 6, 7)):
    t = Table([[flowables]], colWidths=[w])
    t.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.75, BOX), ("LEFTPADDING", (0, 0), (-1, -1), pad[0]),
                           ("RIGHTPADDING", (0, 0), (-1, -1), pad[0]), ("TOPPADDING", (0, 0), (-1, -1), pad[1]),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), pad[2])]))
    return t


def _meta(rows, body):
    t = Table([[Paragraph(f"<b>{a}</b>", body), Paragraph(b, body)] for a, b in rows], colWidths=[1.8 * inch, 1.3 * inch])
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.75, BOX), ("BACKGROUND", (0, 0), (0, -1), TINT),
                           ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                           ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7)]))
    t.hAlign = "RIGHT"
    return t


def _html(text):
    """The small bits of HTML in receipt texts (<b>, <i>, <br>) in ReportLab's form."""
    return re.sub(r"<br\s*/?>", "<br/>", text or "")


def receipt_pdf(r):
    """One donation receipt (the dict from docs.receipt), laid out like print_receipt.html."""
    _fonts()
    d, o = r["d"], r["org"]
    buf = io.BytesIO()
    side, top, bottom = 0.6 * inch, 0.55 * inch, 0.9 * inch
    doc = BaseDocTemplate(buf, pagesize=letter, leftMargin=side, rightMargin=side, topMargin=top, bottomMargin=bottom,
                          title=f"Uplatnica / Receipt #{r['receipt_no']}", author=o["name"])
    width = letter[0] - 2 * side
    foot = f"{o['name']} · {', '.join(o['address'])} · EIN {o['ein']} · {o['web']}"

    def page(canvas, _doc):
        canvas.saveState()
        y = 0.4 * inch
        canvas.setStrokeColor(LINE)
        canvas.setLineWidth(0.75)
        canvas.line(side, y + 14, letter[0] - side, y + 14)
        canvas.setFont("SS", 10.5 * PX)
        canvas.setFillColor(colors.HexColor("#666666"))
        canvas.drawCentredString(letter[0] / 2, y + 3, foot)
        if d.is_void:
            canvas.setFont("SS-Bold", 110 * PX)
            canvas.setFillColor(colors.Color(0.7, 0.15, 0.12, alpha=0.18))
            canvas.translate(letter[0] / 2, letter[1] * 0.55)
            canvas.rotate(18)
            canvas.drawCentredString(0, 0, "VOID")
        canvas.restoreState()

    doc.addPageTemplates([PageTemplate(id="p", frames=[Frame(side, bottom, width, letter[1] - top - bottom, 0, 0, 0, 0)],
                                       onPageEnd=page)])
    body = _style("body", 12.5)
    small = _style("small", 11.5)
    grey = ParagraphStyle("grey", parent=body, textColor=GREY)
    story = [_header(o, width, body, grey, "UPLATNICA / RECEIPT", "Potvrda o donaciji / Donation receipt"), Spacer(0, 18 * PX)]
    donor = [Paragraph("<font name='SS-Bold' size='8.25' color='#555555'>DONATOR / DONOR</font>", body),
             Paragraph(f"<b>{escape(r['donor_name'])}</b>", body)] + [Paragraph(escape(a), body) for a in r["donor_address"]]
    pay = escape(d.method or "") + (f" #{escape(d.check_no)}" if d.check_no else "")
    meta = _meta([("Broj / No.", f"<b>{escape(r['receipt_no'])}</b>"), ("Datum / Date", f"{d.date:%m/%d/%Y}"),
                  ("Način uplate / Payment", pay)], body)
    story.append(_grid([[_box(donor, 3.2 * inch), meta]], [width - 3.1 * inch, 3.1 * inch], valign="TOP", align_right=1))
    th = ParagraphStyle("th", parent=body, fontName="SS-Semi", fontSize=11.5 * PX, textColor=colors.white)
    num = ParagraphStyle("num", parent=body, alignment=TA_RIGHT)
    rows = [[Paragraph("Fond / Fund", th), Paragraph("Opis / Description", th),
             Paragraph("Iznos / Amount", ParagraphStyle("thr", parent=th, alignment=TA_RIGHT))]]
    for i, ln in enumerate(r["lines"]):
        fund = escape(ln.fund.path) + (f" {ln.membership_year}" if ln.membership_year else "")
        note = escape(ln.note or "") + (escape(d.noncash_desc or "") if d.is_in_kind and i == 0 else "")
        rows.append([Paragraph(fund, body), Paragraph(note, body), Paragraph("—" if d.is_in_kind else money(ln.amount), num)])
    tot = ParagraphStyle("tot", parent=body, fontName="SS-Bold", fontSize=14 * PX, leading=14 * PX * 1.4)
    rows.append([Paragraph("Ukupno / Total", tot), "", Paragraph("—" if d.is_in_kind else money(d.total),
                                                                 ParagraphStyle("totn", parent=tot, alignment=TA_RIGHT))])
    n = len(rows) - 1
    items = Table(rows, colWidths=[2.9 * inch, None, 1.3 * inch], repeatRows=1)
    items.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), DARK), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                               ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                               ("LINEBELOW", (0, 1), (-1, n - 1), 0.75, LINE), ("SPAN", (0, n), (1, n)),
                               ("LINEABOVE", (0, n), (-1, n), 1.5, DARK)]))
    story += [Spacer(0, 18 * PX), items]
    if d.memo:
        story += [Spacer(0, 8), Paragraph(escape(d.memo), small)]
    end = [Spacer(0, 18 * PX)] + _spaced(_html_paragraphs(r["thanks"], body))
    goods = Table([[Paragraph(_html(r["goods"]), ParagraphStyle("g", parent=small, textColor=colors.HexColor("#333333")))]], colWidths=[width])
    goods.setStyle(TableStyle([("LINEABOVE", (0, 0), (-1, -1), 0.75, LINE), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                               ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 6)]))
    end += [goods, Spacer(0, 26 * PX), _signature(o, r["signer"], width, body)]
    story.append(KeepTogether(end))
    doc.build(story)
    return buf.getvalue()


def receipt_filename(r):
    return f"Uplatnica-{r['receipt_no']}.pdf"


def _spaced(paras, gap=8 * PX):
    out = []
    for p in paras:
        out += [p, Spacer(0, gap)]
    return out


def _grid(data, widths, valign="TOP", align_right=None):
    t = Table(data, colWidths=widths)
    cmds = [("VALIGN", (0, 0), (-1, -1), valign), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]
    if align_right is not None:
        cmds.append(("ALIGN", (align_right, 0), (align_right, -1), "RIGHT"))
    t.setStyle(TableStyle(cmds))
    return t


def filename(statement):
    return f"Potvrda-{statement['year']}-{statement['h'].code}.pdf"
