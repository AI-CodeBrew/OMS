"""One PostEx load sheet for several stores (user, 2026-12-29: "just like
BarqRaftar").

PostEx makes a load sheet per pickup address - its own header, "No. of
Shipments" and signature boxes each time - so eight stores' few parcels came
out as eight nearly empty pages. PostEx's sheets are still generated and
filed one by one (that is the hand-over); only the PDF handed to the user is
rebuilt here from what those sheets say: the stores' parcels one under the
other, and the totals and signature boxes once, at the end.

Every sheet read is checked against its own "Total Shipment(s)" and "Total
Amount". Anything that doesn't add up, or fails, gives PostEx's own pages
back unchanged - the parcels are handed over by then, so a sheet must always
come out."""

import html
import io
import logging
import re
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

_PKT = ZoneInfo("Asia/Karachi")
_STAMP = r"\d{1,2}/\d{1,2}/\d{2,4}, \d{1,2}:\d{2} [AP]M"
_ROW_START = re.compile(r"(?<!\d)\d{14}(?!\d)")
_ROW = re.compile(
    rf"^(?P<tracking>\d{{14}}) (?P<reference>\S+) (?P<consignee>.*?) ?(?P<booked>{_STAMP}) ?"
    r"(?P<destination>.*?) ?(?P<amount>\d+\.\d{2})(?P<serial>\d+)(?!\S)"
)
# The header's values come after its labels: ... the amount, the number of
# shipments, then the sheet's own date, just before the table's headings.
_TOTALS = re.compile(rf"(?P<amount>\d+\.\d{{2}}) (?P<count>\d+) (?P<date>{_STAMP}) Tracking No")
_NAME = re.compile(r"Total Amount (?P<shipper>.*?) (?P<name>LDS-\w+)")


class UnreadableSheet(Exception):
    pass


def read_sheet(pdf_bytes):
    """{"name", "shipper", "date", "rows"} of one PostEx load sheet PDF, or
    UnreadableSheet when what was read doesn't match the sheet's totals."""
    from pypdf import PdfReader

    return read_text([page.extract_text() or "" for page in PdfReader(io.BytesIO(pdf_bytes)).pages])


def read_text(pages):
    rows, totals, name = [], None, None
    for page in pages:
        text = " ".join(page.split())
        totals = totals or _TOTALS.search(text)
        name = name or _NAME.search(text)
        # The rows end where the signature block starts.
        text = text.split("Tracking No", 1)[-1].split("No. of Shipments", 1)[0]
        starts = [match.start() for match in _ROW_START.finditer(text)]
        for start, end in zip(starts, starts[1:] + [len(text)]):
            row = _ROW.match(text[start:end].strip())
            if row is None:
                raise UnreadableSheet(f"row not understood: {text[start:start + 14]}")
            rows.append({**row.groupdict(), "amount": Decimal(row["amount"])})
    if totals is None or name is None:
        raise UnreadableSheet("header not understood")
    if len(rows) != int(totals["count"]) or len({r["tracking"] for r in rows}) != len(rows):
        raise UnreadableSheet(f"{len(rows)} rows read, sheet says {totals['count']}")
    if sum(r["amount"] for r in rows) != Decimal(totals["amount"]):
        raise UnreadableSheet(f"amounts don't add up to {totals['amount']}")
    return {"name": name["name"], "shipper": name["shipper"], "date": totals["date"], "rows": rows}


def _sections(sheets):
    """[{"store", "sheet", "date", "rows"}] - a section per store on each
    sheet. Store, customer name and reference as OMS has them; PostEx's own
    text for a parcel OMS doesn't know."""
    from core.models import Organization

    from .models import PostExShipment

    numbers = [row["tracking"] for sheet in sheets for row in sheet["rows"]]
    known = {
        s.tracking_number: s
        for s in PostExShipment.all_objects.filter(tracking_number__in=numbers).select_related("order")
    }
    names = {
        str(pk): name
        for pk, name in Organization.objects.filter(
            id__in={s.organization_id for s in known.values()}
        ).values_list("id", "name")
    }
    sections = {}
    for sheet in sheets:
        for row in sheet["rows"]:
            shipment = known.get(row["tracking"])
            store = names.get(str(shipment.organization_id), "") if shipment else ""
            section = sections.setdefault(
                (sheet["name"], store),
                {"store": store, "sheet": sheet["name"], "date": sheet["date"], "rows": []},
            )
            if shipment:
                row = {
                    **row,
                    "reference": shipment.reference or row["reference"],
                    "consignee": shipment.order.customer_name or row["consignee"],
                }
            section["rows"].append(row)
    # A store's sheets next to each other, stores in first-seen order.
    order = list(dict.fromkeys(section["store"] for section in sections.values()))
    return sorted(sections.values(), key=lambda section: order.index(section["store"]))


def _money(amount):
    return f"{amount:,.0f}" if amount == amount.to_integral_value() else f"{amount:,.2f}"


def build_html(shipper, sections, generated_at=None):
    esc = html.escape
    stamp = (generated_at or datetime.now(_PKT)).astimezone(_PKT).strftime("%d/%m/%Y %I:%M %p")
    # The booking date without its time: with it every row took two lines.
    body, serial = [], 0
    for section in sections:
        rows = []
        for row in section["rows"]:
            serial += 1
            rows.append(
                f"<tr><td>{serial}</td><td>{esc(row['tracking'])}</td><td>{esc(row['reference'])}</td>"
                f"<td class='l'>{esc(row['consignee'])}</td><td>{esc(row['booked'].split(',')[0])}</td>"
                f"<td>{esc(row['destination'])}</td><td class='r'>{_money(row['amount'])}</td></tr>"
            )
        count = len(section["rows"])
        body.append(
            f"<tr class='store'><td colspan='7'><b>{esc(section['store'] or 'Other')}</b> - {count} "
            f"parcel{'' if count == 1 else 's'}, Rs {_money(sum(r['amount'] for r in section['rows']))}"
            f"<span>{esc(section['sheet'])} &nbsp; {esc(section['date'])}</span></td></tr>" + "".join(rows)
        )
    total = _money(sum(row["amount"] for section in sections for row in section["rows"]))
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>PostEx Load Sheet</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ font-family: "Segoe UI", Arial, sans-serif; color: #111; margin: 0; font-size: 13px; }}
  h1 {{ text-align: center; font-size: 22px; font-weight: 600; margin: 0 0 6px; }}
  .info {{ display: flex; justify-content: space-between; margin: 0 0 8px; font-size: 14px; }}
  table {{ width: 100%; border-collapse: collapse; }}
  th, td {{ border: 1px solid #000; padding: 3px 5px; text-align: center; }}
  thead {{ display: table-header-group; }}
  tr {{ page-break-inside: avoid; }}
  .l {{ text-align: left; }} .r {{ text-align: right; }}
  .store td {{ text-align: left; background: #eee; font-size: 14px; }}
  .store {{ page-break-after: avoid; }}
  .store span {{ float: right; font-size: 12px; }}
  .end {{ page-break-inside: avoid; margin-top: 12px; }}
  .end td {{ text-align: left; padding: 7px 8px; font-size: 14px; width: 50%; }}
  .end .sign td {{ height: 46px; vertical-align: top; }}
</style></head>
<body>
  <h1>PostEx LOAD SHEET</h1>
  <div class="info"><div><b>Shipper:</b> {esc(shipper)}</div><div><b>Printed:</b> {stamp}</div></div>
  <table>
    <thead><tr><th>Sr.</th><th>Tracking No</th><th>Order Ref.</th><th>Consignee</th>
      <th>Booked</th><th>Destination</th><th>Amount</th></tr></thead>
    <tbody>{"".join(body)}</tbody>
  </table>
  <table class="end">
    <tr><td><b>No. of Shipments:</b> {serial}</td><td><b>Total Amount:</b> Rs {total}</td></tr>
    <tr><td><b>Shipment Picked:</b></td><td><b>Rider Name:</b></td></tr>
    <tr class="sign"><td><b>Client Signature:</b></td><td><b>Rider Signature:</b></td></tr>
    <tr class="sign"><td colspan="2"><b>For Office Use:</b></td></tr>
  </table>
</body></html>"""


def combine(pdf_parts):
    """One account's PostEx load sheets as a list of PDFs to hand out: a
    single combined sheet, or `pdf_parts` as they are when there is only one
    or they can't be combined safely."""
    if len(pdf_parts) < 2:
        return pdf_parts
    from integrations.barqraftar.loadsheet import render_pdf

    try:
        # The same sheet twice (saved copies) is one sheet.
        sheets = list({sheet["name"]: sheet for sheet in map(read_sheet, pdf_parts)}.values())
        shipper = ", ".join(dict.fromkeys(sheet["shipper"] for sheet in sheets))
        return [render_pdf(build_html(shipper, _sections(sheets)), context="PostEx load sheet", page_numbers=True)]
    except Exception:
        logger.exception("postex: could not combine %s load sheets - giving PostEx's own pages", len(pdf_parts))
        return pdf_parts
