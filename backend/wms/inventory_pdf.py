"""The Inventory table as a printable PDF - the Inventory page's Download
PDF (user, 2026-12-12). The same rows and columns as Export (the CSV,
inventory_io.EXPORT_HEADER) except Warehouse, Reorder Level, Order Placed and
Damaged / Lost, left out here to keep it concise (user, 2026-12-30), with the page's tab / card / search, on A4
landscape: every column fits the page's width (product names wrap), every
row is there (as many pages as it takes, the header row repeated on each),
and a Total row at the end. Rendered with the same Playwright HTML -> PDF
worker as the PO PDF (wms/po_pdf.py)."""

from datetime import datetime
from html import escape
from zoneinfo import ZoneInfo

PKT = ZoneInfo("Asia/Karachi")

# (header, row key, width %) - in Export's order.
COLUMNS = [
    ("SKU", "sku", 12),
    ("Product Name", "product_name", 34),
    ("Available", "available", 8),
    ("Total Inbound", "total_inbound", 7.5),
    ("Reserved for Dispatch", "reserved", 8.5),
    ("Delivered", "delivered", 7.5),
    ("Dispatched", "dispatched", 7.5),
    ("Failed Delivery", "failed_delivery", 7.5),
    ("Return in Transit", "return_in_transit", 7.5),
]  # widths add up to 100
TEXT_KEYS = {"sku", "product_name"}
CARD_LABELS = {"": "All", "active": "Active SKUs", "inactive": "Inactive SKUs", "out_of_stock": "Out of Stock"}
TAB_LABELS = {"with": "Inventory", "missing": "No SKUs"}


def _num(value):
    return int(value or 0)


def inventory_html(rows, summary, store_name, *, search="", activity="", sku_filter="", performance=""):
    """`rows`, `summary`: services.inventory_overview's. `performance`: the
    product summary put after the table (product_performance)."""
    body = []
    totals = {key: 0 for _h, key, _w in COLUMNS if key not in TEXT_KEYS}
    for r in rows:
        cells = []
        for _header, key, _width in COLUMNS:
            if key in TEXT_KEYS:
                cells.append(f"<td class='t'>{escape(str(r.get(key) or '-'))}</td>")
            else:
                value = _num(r.get(key))
                totals[key] += value
                css = "n neg" if value < 0 else ("n strong" if key == "available" else "n")
                cells.append(f"<td class='{css}'>{value:,}</td>")
        body.append(f"<tr>{''.join(cells)}</tr>")

    total_cells = "".join(
        f"<td class='n'>{totals[key]:,}</td>" for _h, key, _w in COLUMNS if key not in TEXT_KEYS
    )
    foot = (
        f"<tr class='total'><td colspan='{len(TEXT_KEYS)}' class='t'>Total ({len(rows):,} "
        f"{'product' if len(rows) == 1 else 'products'})</td>{total_cells}</tr>"
        if rows else ""
    )
    cols = "".join(f"<col style='width:{w}%'>" for _h, _k, w in COLUMNS)
    heads = "".join(
        f"<th class='{'t' if key in TEXT_KEYS else 'n'}'>{escape(h)}</th>" for h, key, _w in COLUMNS
    )
    empty = f"<tr><td colspan='{len(COLUMNS)}' class='t empty'>No products</td></tr>"

    filters = [f"Tab: {TAB_LABELS.get(sku_filter, 'All')}", f"Card: {CARD_LABELS.get(activity, 'All')}"]
    if search:
        filters.append(f"Search: &ldquo;{escape(search)}&rdquo;")
    stamp = datetime.now(PKT).strftime("%d/%m/%Y, %I:%M %p")
    boxes = "".join(
        f"<div class='box'><span class='label'>{label}</span><div class='val {tone}'>{_num(summary.get(key)):,}</div></div>"
        for label, key, tone in (
            ("Total SKUs", "total", ""),
            ("Active SKUs", "active", "green"),
            ("Inactive SKUs", "inactive", "amber"),
            ("Out of Stock", "out_of_stock", "red"),
        )
    )
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Inventory Report</title>
<style>
  body {{ font-family: Arial, Helvetica, sans-serif; color: #0f172a; font-size: 11px; margin: 0; }}
  .top {{ display: flex; justify-content: space-between; align-items: flex-end;
          border-bottom: 3px solid #1e1b4b; padding-bottom: 8px; margin-bottom: 10px; }}
  .brand {{ font-size: 20px; font-weight: 800; color: #1e1b4b; letter-spacing: .5px; }}
  .brand small {{ display: block; font-size: 10px; font-weight: 500; color: #64748b; letter-spacing: 0; }}
  .doc {{ text-align: right; font-size: 11px; color: #475569; }}
  .doc .title {{ font-size: 16px; font-weight: 700; color: #0f172a; }}
  .grid {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; margin-bottom: 10px; }}
  .box {{ border: 1px solid #e2e8f0; border-radius: 6px; padding: 5px 8px; }}
  .label {{ display: block; font-size: 9.5px; font-weight: 700; text-transform: uppercase; color: #64748b; letter-spacing: .4px; }}
  .val {{ font-size: 16px; font-weight: 700; margin-top: 1px; }}
  .green {{ color: #16a34a; }} .amber {{ color: #d97706; }} .red {{ color: #dc2626; }}
  table {{ width: 100%; border-collapse: collapse; table-layout: fixed; }}
  thead {{ display: table-header-group; }}
  tr {{ page-break-inside: avoid; break-inside: avoid; }}
  th {{ background: #f1f5f9; font-size: 9px; text-transform: uppercase; color: #475569; padding: 5px 4px;
        border: 1px solid #cbd5e1; vertical-align: middle; line-height: 1.25; overflow-wrap: anywhere; }}
  td {{ padding: 3.5px 4px; border: 1px solid #e2e8f0; vertical-align: top; }}
  tbody tr:nth-child(even) td {{ background: #f8fafc; }}
  .t {{ text-align: left; overflow-wrap: anywhere; word-break: break-word; }}
  .n {{ text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; }}
  .strong {{ font-weight: 700; }}
  .neg {{ color: #dc2626; font-weight: 700; }}
  th.n, th.t {{ white-space: normal; }}
  .total td {{ background: #e0e7ff !important; font-weight: 800; border-top: 2px solid #1e1b4b; }}
  h2 {{ font-size: 14px; color: #1e1b4b; margin: 0 0 6px; }}
  h2 small {{ font-size: 10px; font-weight: 400; color: #64748b; margin-left: 6px; }}
  .perf {{ margin-top: 16px; page-break-inside: avoid; break-inside: avoid; }}
  .perf td {{ padding: 2px 4px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
  .g td {{ background: #f8fafc; font-weight: 800; }}
  .g {{ page-break-after: avoid; break-after: avoid; }}
  .empty {{ text-align: center; color: #64748b; padding: 12px; }}
</style></head>
<body>
  <div class="top">
    <div class="brand">FynkTech<small>Inventory Report for {escape(store_name or '')}</small></div>
    <div class="doc"><div class="title">Inventory Report</div>{' &middot; '.join(filters)}<br>Generated {stamp}</div>
  </div>
  <div class="grid">{boxes}</div>
  <table>
    <colgroup>{cols}</colgroup>
    <thead><tr>{heads}</tr></thead>
    <tbody>{''.join(body) or empty}{foot}</tbody>
  </table>
  {performance}
</body></html>"""
