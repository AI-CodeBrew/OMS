"""2 or 4 airway bills on one sheet, like BarqRaftar's labels (user,
2026-12-02).

The couriers' own PDFs aren't one bill per page:
- PostEx puts 3 bills on each A4 page, stacked.
- Leopards puts 1 slip at the top of each A4 page, and the rest is blank.
So shrinking whole pages (the first version) gave 6 PostEx bills on a sheet
and small Leopards slips with blank gaps. Instead, each bill is cut out of
the courier's page and exactly `per_page` bills (2 or 4) go on each A4
sheet, as big as they fit (never bigger than the courier made them), packed
from the top. 2 per sheet looks like BarqRaftar's: two bills one above the
other.

A bill is found by text the courier prints once on every bill (its
"anchor") and is a fixed band above and below it, measured from real PDFs
(2026-12-02). Nothing is redrawn: the courier's page is placed and clipped
to the band, so barcodes and QR codes are only scaled.

**Safety.** Every piece of text on a page must fall inside one of its bills'
bands, and bands must not overlap. If a page fails that (e.g. the courier
changed its layout), or anything else goes wrong, the courier's PDF is sent
exactly as it came. A bill is never cut in half or mixed with another.

Only the download changes: the saved print batch keeps the courier's own
PDF, and booking, tracking and load sheets are not touched.
"""

import io
import logging

logger = logging.getLogger(__name__)

PER_PAGE_CHOICES = (1, 2, 4)

# One courier's bills: `anchor` is text printed once per bill; the bill is
# the band from `below` points under the anchor's baseline to `above`
# points over it (PDF points, y up). Measured 2026-12-02:
# - PostEx: 3 bills per A4 page, 258 pt apart, 7 pt of white between them.
#   "Consignee Information" is the header row of each bill's table; the
#   logo and barcodes reach 44 pt above it, the Order Details box ends
#   207 pt below it.
# - Leopards: 1 slip per A4 page. "Tracking #" is in its right-hand box; the
#   logo reaches 132 pt above it, the website/WhatsApp footer line 202 pt
#   below it.
COURIER_BILLS = (
    {"courier": "PostEx", "anchor": "Consignee Information", "above": 47.0, "below": 210.5},
    {"courier": "Leopards", "anchor": "Tracking #", "above": 138.0, "below": 207.0},
)

# A4 in PDF points, portrait.
_A4_W, _A4_H = 595.28, 841.89
# Printers can't print to the very edge.
_MARGIN = 12.0
# White between bills on a sheet, for cutting.
_GAP = 10.0


class _LayoutError(Exception):
    """The page isn't a layout this module knows - send the courier's PDF."""


def per_page_from(data):
    """The `per_page` asked for in a request body: 1, 2 or 4 (anything
    else is 1, the courier's own layout)."""
    try:
        value = int((data or {}).get("per_page") or 1)
    except (TypeError, ValueError, AttributeError):
        return 1
    return value if value in PER_PAGE_CHOICES else 1


def _text_items(page):
    """[(text, x, y)] of every piece of text on the page, y = baseline in
    page space."""
    items = []

    def visit(text, cm, tm, _font, _size):
        if not text or not text.strip():
            return
        # Text space -> page space: tm x cm.
        x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
        y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
        items.append((text.strip(), x, y))

    page.extract_text(visitor_text=visit)
    return items


def _page_bills(page):
    """The bills on one courier page: [(bottom, top)] bands, top of the page
    first. Raises _LayoutError when the page doesn't pass the checks in the
    module docstring."""
    items = _text_items(page)
    if not items:
        raise _LayoutError("no text on the page")
    box = page.mediabox
    page_bottom, page_top = float(box.bottom), float(box.top)

    for profile in COURIER_BILLS:
        anchors = sorted({round(y, 1) for text, _x, y in items if text == profile["anchor"]}, reverse=True)
        if not anchors:
            continue
        bands = []
        for y in anchors:
            bottom = max(y - profile["below"], page_bottom)
            top = min(y + profile["above"], page_top)
            if bands and top > bands[-1][0] + 0.5:
                raise _LayoutError(f"{profile['courier']}: bills overlap")
            bands.append((bottom, top))
        # Every piece of text belongs to a bill, so nothing is cut off.
        # (A baseline sits at least ~2 pt above a band's bottom and its
        # letters below the band's top.)
        for text, _x, y in items:
            if not any(bottom - 1 <= y <= top - 3 for bottom, top in bands):
                raise _LayoutError(f"{profile['courier']}: text outside the bills ({text[:30]!r} at y={y:.0f})")
        return bands
    raise _LayoutError("no known airway bill on the page")


def _grid(bill_w, bill_h, per_page):
    """(sheet width, sheet height, columns, rows, scale) that shows bills of
    this size biggest, never above their own size. Portrait A4 wins unless
    landscape makes the bills clearly (10%) bigger."""
    if per_page == 2:
        options = [(_A4_W, _A4_H, 1, 2), (_A4_H, _A4_W, 2, 1)]
    else:
        options = [(_A4_W, _A4_H, 1, 4), (_A4_W, _A4_H, 2, 2), (_A4_H, _A4_W, 2, 2)]
    portrait = landscape = None
    for sheet_w, sheet_h, cols, rows in options:
        cell_w = (sheet_w - 2 * _MARGIN - (cols - 1) * _GAP) / cols
        cell_h = (sheet_h - 2 * _MARGIN - (rows - 1) * _GAP) / rows
        option = (sheet_w, sheet_h, cols, rows, min(1.0, cell_w / bill_w, cell_h / bill_h))
        if sheet_w > sheet_h:
            if landscape is None or option[4] > landscape[4]:
                landscape = option
        elif portrait is None or option[4] > portrait[4]:
            portrait = option
    return landscape if landscape[4] > portrait[4] * 1.10 else portrait


def _page_as_form(writer, page):
    """The courier page as one Form XObject in `writer` - its drawing and
    its resources (fonts, images) stored once, however many of its bills
    are placed. Images several pages share are copied once too (pypdf's
    clone remembers what it already copied)."""
    from pypdf.generic import ArrayObject, DecodedStreamObject, FloatObject, NameObject

    contents = page.get_contents()
    form = DecodedStreamObject()
    form.set_data(contents.get_data() if contents is not None else b"")
    form[NameObject("/Type")] = NameObject("/XObject")
    form[NameObject("/Subtype")] = NameObject("/Form")
    form[NameObject("/BBox")] = ArrayObject([FloatObject(float(v)) for v in page.mediabox])
    resources = page.get("/Resources")
    if resources is not None:
        form[NameObject("/Resources")] = resources.get_object().clone(writer)
    return writer._add_object(form.flate_encode())


def count_bills(pdf_bytes, courier="Leopards"):
    """How many of `courier`'s bills the PDF holds (its anchor text, once per
    bill), or None when it can't be read."""
    try:
        from pypdf import PdfReader

        profile = next(p for p in COURIER_BILLS if p["courier"] == courier)
        reader = PdfReader(io.BytesIO(pdf_bytes))
        return sum(
            len({round(y, 1) for text, _x, y in _text_items(page) if text == profile["anchor"]})
            for page in reader.pages
        )
    except Exception:
        logger.exception("airway bills: could not count the %s bills", courier)
        return None


def leopards_piece_copies(pdf_bytes, pieces):
    """A Leopards slip booked as `pieces` pieces but holding fewer waybills
    than that (user, 2026-12-17: "if Leopards gives only one slip ... copy +
    stamp 1/3"): its first page `pieces` times, each copy stamped "1/3",
    "2/3", "3/3" in bold to the right of the slip's "Pieces" line, where the
    slip is blank. Nothing of Leopards' is changed or covered. A slip that
    already has a waybill per piece - Leopards' own "(1/3)" ones - or one
    that can't be read comes back as it is."""
    if not pdf_bytes or pieces < 2:
        return pdf_bytes
    try:
        from pypdf import PdfReader, PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        have = count_bills(pdf_bytes)
        if have is None or have >= pieces:
            return pdf_bytes
        first = PdfReader(io.BytesIO(pdf_bytes)).pages[0]
        items = _text_items(first)
        row = next((y for text, _x, y in items if text == "Pieces"), None)
        if row is None:
            anchor = next((y for text, _x, y in items if text == "Tracking #"), None)
            if anchor is None:
                return pdf_bytes
            row = anchor - 75.0  # where "Pieces" sits on Leopards' slip
        right_of_row = max((x for _t, x, y in items if abs(y - row) < 2), default=450.0)
        x = min(right_of_row + 40.0, float(first.mediabox.right) - 60.0)

        writer = PdfWriter()
        for number in range(1, pieces + 1):
            page = writer.add_page(PdfReader(io.BytesIO(pdf_bytes)).pages[0])
            resources = page.get("/Resources")
            resources = resources.get_object() if resources is not None else DictionaryObject()
            fonts = resources.get("/Font")
            fonts = fonts.get_object() if fonts is not None else DictionaryObject()
            fonts[NameObject("/OMSPiece")] = DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica-Bold"),
            })
            resources[NameObject("/Font")] = fonts
            page[NameObject("/Resources")] = resources
            contents = page.get_contents()
            stamp = f"BT /OMSPiece 16 Tf 1 0 0 1 {x:.1f} {row - 4:.1f} Tm ({number}/{pieces}) Tj ET"
            stream = DecodedStreamObject()
            stream.set_data(b"q\n" + (contents.get_data() if contents is not None else b"") + b"\nQ\n" + stamp.encode())
            page.replace_contents(stream)
        buffer = io.BytesIO()
        writer.write(buffer)
        return buffer.getvalue()
    except Exception:
        logger.exception("airway bills: could not make the Leopards piece copies - sending the slip as it is")
        return pdf_bytes


def n_up(pdf_bytes, per_page):
    """`pdf_bytes` (PostEx or Leopards airway bills) re-laid with exactly
    `per_page` (2 or 4) bills on each A4 sheet, in the courier's order (page
    by page, top to bottom). Any other `per_page`, or any page that isn't a
    known airway bill layout, returns `pdf_bytes` unchanged."""
    if per_page not in (2, 4) or not pdf_bytes:
        return pdf_bytes
    try:
        from pypdf import PdfReader, PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        reader = PdfReader(io.BytesIO(pdf_bytes))
        bills = []  # (page index, left, right, bottom, top)
        for index, page in enumerate(reader.pages):
            if page.rotation:
                raise _LayoutError("rotated page")
            left, right = float(page.mediabox.left), float(page.mediabox.right)
            for bottom, top in _page_bills(page):
                bills.append((index, left, right, bottom, top))
        if not bills:
            return pdf_bytes

        bill_w = max(right - left for _i, left, right, _b, _t in bills)
        bill_h = max(top - bottom for _i, _l, _r, bottom, top in bills)
        sheet_w, sheet_h, cols, rows, scale = _grid(bill_w, bill_h, per_page)
        cell_w = (sheet_w - 2 * _MARGIN - (cols - 1) * _GAP) / cols

        writer = PdfWriter()
        forms = {}  # page index -> its Form XObject
        for start in range(0, len(bills), per_page):
            sheet = writer.add_blank_page(width=sheet_w, height=sheet_h)
            xobjects = DictionaryObject()
            ops = []
            for slot, (index, left, right, bottom, top) in enumerate(bills[start:start + per_page]):
                if index not in forms:
                    forms[index] = _page_as_form(writer, reader.pages[index])
                name = f"/Bill{index}"
                xobjects[NameObject(name)] = forms[index]
                col, row = slot % cols, slot // cols
                # Packed from the top (like BarqRaftar's labels), centred in
                # its column.
                width, height = (right - left) * scale, (top - bottom) * scale
                dest_left = _MARGIN + col * (cell_w + _GAP) + (cell_w - width) / 2
                dest_bottom = sheet_h - _MARGIN - row * (bill_h * scale + _GAP) - height
                # Clip to this bill's place on the sheet, then draw the
                # courier page so the bill lands in it - only the bill shows.
                ops.append(
                    f"q {dest_left:.3f} {dest_bottom:.3f} {width:.3f} {height:.3f} re W n "
                    f"{scale:.5f} 0 0 {scale:.5f} {dest_left - left * scale:.3f} {dest_bottom - bottom * scale:.3f} cm "
                    f"{name} Do Q"
                )
            sheet[NameObject("/Resources")] = DictionaryObject({NameObject("/XObject"): xobjects})
            content = DecodedStreamObject()
            content.set_data("\n".join(ops).encode())
            sheet[NameObject("/Contents")] = writer._add_object(content.flate_encode())

        buffer = io.BytesIO()
        writer.write(buffer)
        return buffer.getvalue()
    except _LayoutError as exc:
        logger.warning("airway bills: kept the courier's own layout - %s", exc)
        return pdf_bytes
    except Exception:
        logger.exception("airway bills: could not put %s per page - sending the courier's own layout", per_page)
        return pdf_bytes
