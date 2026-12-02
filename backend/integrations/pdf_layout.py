"""Several airway bills on one sheet (user, 2026-12-02).

PostEx and Leopards send one airway bill per page. The packers used to set
"4 pages per sheet" in the printer, and those prints scan fine. The
download can now do that layout itself: `n_up` puts 2 or 4 of the courier's
pages on one A4 sheet. Each page is shrunk as a whole and never cut or
redrawn, so the barcodes are only scaled, the same as the printer does.

Only the downloaded copy changes. The saved print batch keeps the courier's
own one-per-page PDF, and booking, tracking and load sheets are not touched.
If anything goes wrong, the courier's PDF is returned as it was, so a print
never fails because of the layout.
"""

import io
import logging

logger = logging.getLogger(__name__)

PER_PAGE_CHOICES = (1, 2, 4)

# A4 in PDF points, portrait.
_A4_W, _A4_H = 595.28, 841.89
# Printers can't print to the very edge, so leave about 4 mm around the
# sheet. Nothing is lost when it's printed at "Actual size".
_MARGIN = 12.0


def per_page_from(data):
    """The `per_page` asked for in a request body: 1, 2 or 4 (anything
    else is 1, the courier's own layout)."""
    try:
        value = int((data or {}).get("per_page") or 1)
    except (TypeError, ValueError, AttributeError):
        return 1
    return value if value in PER_PAGE_CHOICES else 1


def _grids(per_page):
    """(sheet width, sheet height, columns, rows) to choose from: A4 either
    way round, as a printer's "pages per sheet" does."""
    if per_page == 2:
        return [(_A4_W, _A4_H, 1, 2), (_A4_H, _A4_W, 2, 1)]
    return [(_A4_W, _A4_H, 2, 2), (_A4_H, _A4_W, 2, 2)]


def best_grid(page_w, page_h, per_page):
    """The grid that shows a page of this size biggest. For a portrait A4
    page: 2 per sheet sit side by side on a landscape sheet, and 4 per sheet
    form a 2 x 2 grid on a portrait sheet. A wide, half-page bill sits 2 one
    above the other on a portrait sheet."""
    best = None
    for sheet_w, sheet_h, cols, rows in _grids(per_page):
        cell_w = (sheet_w - 2 * _MARGIN) / cols
        cell_h = (sheet_h - 2 * _MARGIN) / rows
        scale = min(cell_w / page_w, cell_h / page_h)
        if best is None or scale > best[0] + 1e-6:
            best = (scale, sheet_w, sheet_h, cols, rows)
    return best[1:]


def n_up(pdf_bytes, per_page):
    """`pdf_bytes` with `per_page` (2 or 4) pages on each A4 sheet, in
    reading order (left to right, top to bottom). Any other `per_page`, an
    empty file or any error returns `pdf_bytes` unchanged."""
    if per_page not in (2, 4) or not pdf_bytes:
        return pdf_bytes
    try:
        from pypdf import PdfReader, PdfWriter, Transformation

        reader = PdfReader(io.BytesIO(pdf_bytes))
        pages = list(reader.pages)
        if len(pages) < 2:
            return pdf_bytes

        for page in pages:
            # A page the courier marked "rotate" is turned for real first,
            # so it isn't placed sideways.
            if page.rotation:
                page.transfer_rotation_to_content()

        # pypdf clips each placed page to its trim box (crop box, else
        # media box), so the same box is what gets sized.
        first = pages[0].trimbox
        sheet_w, sheet_h, cols, rows = best_grid(float(first.width), float(first.height), per_page)
        cell_w = (sheet_w - 2 * _MARGIN) / cols
        cell_h = (sheet_h - 2 * _MARGIN) / rows

        writer = PdfWriter()
        sheet = None
        for index, page in enumerate(pages):
            slot = index % per_page
            if slot == 0:
                sheet = writer.add_blank_page(width=sheet_w, height=sheet_h)
            box = page.trimbox
            page_w, page_h = float(box.width), float(box.height)
            if page_w <= 0 or page_h <= 0:
                return pdf_bytes
            scale = min(cell_w / page_w, cell_h / page_h)
            col, row = slot % cols, slot // cols
            # Centred in its cell; rows count down from the top of the sheet.
            left = _MARGIN + col * cell_w + (cell_w - page_w * scale) / 2
            bottom = sheet_h - _MARGIN - (row + 1) * cell_h + (cell_h - page_h * scale) / 2
            sheet.merge_transformed_page(
                page,
                Transformation().scale(scale).translate(
                    left - float(box.left) * scale, bottom - float(box.bottom) * scale
                ),
            )

        buffer = io.BytesIO()
        writer.write(buffer)
        return buffer.getvalue()
    except Exception:
        logger.exception("airway bills: could not put %s per page - sending the courier's own layout", per_page)
        return pdf_bytes
