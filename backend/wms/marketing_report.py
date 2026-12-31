"""The Marketing Report PDF - the Inventory page's button next to Download
PDF (user, 2026-12-31), laid out like the "Stock report for marketing" the
user had made: what to restock before scaling ads, what is safe to push,
what isn't moving, and what to run no ads on. Then how well each product
delivers (wms/product_performance.py), so ads aren't scaled on a product
that mostly comes back. A4 upright, large text."""

from datetime import datetime
from html import escape
from zoneinfo import ZoneInfo

from .product_performance import GROUPS, LOW_STOCK_DAYS, MIN_FINISHED, WEAK

PKT = ZoneInfo("Asia/Karachi")

SELLING = 3  # open orders from which a product is selling
FEW_LEFT = 15
UNITS_PER_OPEN_ORDER = 2
SHORT_REPORT = 15  # up to this many products, sections run on without a new page each


def open_orders(row):
    return row["reserved"] + row["dispatched"]


def failed_or_returning(row):
    return row["failed_delivery"] + row["return_in_transit"]


def stock_group(row, days_left=None):
    """"out", "restock", "push", "still" (not moving) or "last". `days_left`:
    how long the stock lasts at the pace it is ordered, when known - so this
    never says push where the performance page says reorder first."""
    stock, open_ = row["available"], open_orders(row)
    if stock <= 0:
        return "out"
    if open_ >= SELLING:
        short = stock <= FEW_LEFT or stock < UNITS_PER_OPEN_ORDER * open_
        return "restock" if short or (days_left is not None and days_left < LOW_STOCK_DAYS) else "push"
    return "last" if stock <= FEW_LEFT else "still"


def _name(row):
    return escape(row["product_name"] or row["sku"] or "-")


def _head(tone, title, note, count):
    return (
        f"<div class='h {tone}'><span class='dot'></span><b>{title}</b><span class='count'>{count}</span></div>"
        f"<p class='note'>{note}</p>"
    )


def _table(rows, last_header, last_value, rates):
    body = []
    for row in rows:
        rate = rates.get((row["sku"] or "").strip().upper())
        shown = "<td class='zero'>-</td>" if rate is None else f"<td class='{'bad' if rate < WEAK else ''}'>{rate}%</td>"
        cells = "".join(f"<td class='{'' if value else 'zero'}'>{value:,}</td>" for value in (open_orders(row), last_value(row)))
        body.append(f"<tr><td class='p'>{_name(row)}</td><td><b>{row['available']:,}</b></td>{cells}{shown}</tr>")
    return (
        f"<table class='main'><thead><tr><th class='p'>Product</th><th>In stock</th><th>Open orders</th><th>{last_header}</th>"
        f"<th>Delivered %</th></tr></thead><tbody>{''.join(body)}</tbody></table>"
    )


def _pairs(rows, *, stock):
    """Names two to a line, read down the first column, then the second."""
    half = (len(rows) + 1) // 2
    cell = lambda r: f"<td class='p'>{_name(r)}</td><td><b>{r['available'] if stock else ''}</b></td>" if r else "<td></td><td></td>"
    lines = "".join(
        f"<tr>{cell(rows[i])}<td class='gap'></td>{cell(rows[half + i] if half + i < len(rows) else None)}</tr>" for i in range(half)
    )
    return f"<table class='pairs'><tbody>{lines}</tbody></table>"


def _performance(products):
    parts = []
    for group, heading, colour, limit in GROUPS:
        found = [r for r in products if r["group"] == group]
        found.sort(key=lambda r: (-r["rate"], -r["orders"]) if group == "good" else (-r["orders"], r["name"]))
        if not found:
            continue
        more = f" (top {limit} of {len(found)})" if len(found) > limit else ""
        parts.append(f"<tr class='g'><td colspan='7' style='color:{colour}'>{escape(heading)}{more}</td></tr>")
        for r in found[:limit]:
            rate = "-" if r["rate"] is None else f"{r['rate']}%"
            numbers = "".join(f"<td>{r[key]:,}</td>" for key in ("orders", "delivered", "returned", "cancelled"))
            parts.append(
                f"<tr><td class='p'>{escape(r['name'] or r['sku'] or '-')}</td>{numbers}"
                f"<td style='color:{colour}'><b>{rate}</b></td><td class='step'>{escape(r['action'])}</td></tr>"
            )
    return (
        "<table class='perf'><colgroup><col style='width:29%'><col style='width:8%'><col style='width:10.5%'>"
        "<col style='width:10%'><col style='width:10.5%'><col style='width:7%'><col style='width:25%'></colgroup><thead><tr>"
        "<th class='p'>Product</th><th>Orders</th><th>Delivered</th><th>Returned</th><th>Cancelled</th>"
        f"<th>Del. %</th><th class='step'>Next step</th></tr></thead><tbody>{''.join(parts)}</tbody></table>"
    )


def marketing_html(rows, products, store_name, *, search="", now=None):
    """`rows`: services.inventory_overview's. `products`:
    product_performance's, [] when there are none."""
    groups = {"restock": [], "push": [], "still": [], "last": [], "out": []}
    days_left = {r["sku"]: r["stock_days"] for r in products if r["sku"]}
    for row in rows:
        groups[stock_group(row, days_left.get((row["sku"] or "").strip().upper()))].append(row)
    for key in ("restock", "push"):
        groups[key].sort(key=lambda r: (-open_orders(r), -r["available"]))
    for key in ("still", "last"):
        groups[key].sort(key=lambda r: -r["available"])
    restock, push, still, last, out = groups.values()
    rates = {r["sku"]: r["rate"] for r in products if r["sku"] and r["finished"] >= MIN_FINISHED}
    units = lambda found: sum(r["available"] for r in found)

    stamp = (now or datetime.now(PKT)).astimezone(PKT).strftime("%a %d %b %Y<br>%I:%M %p")
    title = lambda text: f"<div class='top'><h1>{text}</h1><div class='date'>{stamp}</div></div>"
    cards = "".join(
        f"<div class='card {tone}'><strong>{len(found)}</strong><b>{label}</b><span>{note}</span></div>"
        for tone, found, label, note in (
            ("red", restock, "Restock", f"{units(restock):,} units left"),
            ("green", push, "Push ads", f"{units(push):,} units ready"),
            ("amber", still, "Not moving", f"{units(still):,} units sitting"),
            ("grey", last, "Last pieces", f"{units(last):,} units left"),
            ("grey", out, "Out of stock", "no ads"),
        )
    )
    first = []
    if restock:
        first.append(
            _head("red", "Restock before scaling ads", "Orders are coming in but stock is running short.", len(restock))
            + _table(restock, "Failed / returning", failed_or_returning, rates)
        )
    if push:
        first.append(
            _head("green", "Safe to push", "Orders are coming in and there is stock to cover them.", len(push))
            + _table(push, "Failed / returning", failed_or_returning, rates)
        )
    if not rows:
        first.append("<p class='note'>No products in stock to report on.</p>")
    first.append(
        "<p class='foot'>Open orders = reserved + dispatched, not yet delivered. Failed / returning = failed delivery + return "
        f"in transit. Delivered % = last 60 days, out of delivered + returned; red is under {WEAK}%, check it before spending "
        f"on ads; - means under {MIN_FINISHED} finished orders.</p>"
    )
    pages = [("Marketing Report", "".join(first))]
    if still:
        pages.append((
            "Not moving",
            _head("amber", "Needs a new ad, bundle or discount",
                  f"Stock is available but there are {SELLING - 1} or fewer open orders. Biggest stock first.", len(still))
            + _table(still, "Delivered", lambda r: r["delivered"], rates),
        ))
    none = ""
    if last:
        none += _head("grey", "Last pieces", f"{FEW_LEFT} or fewer left and almost no open orders. Clear them out or reorder.",
                      len(last)) + _pairs(last, stock=True)
    if out:
        none += _head("grey", "Out of stock", "Turn off any ads still running on these.", len(out)) + _pairs(out, stock=False)
    if none:
        pages.append(("No new ads", none + (
            f"<p class='foot'>How products are sorted. Selling: {SELLING} or more open orders. Restock: selling, with {FEW_LEFT} or "
            f"fewer left, less than {UNITS_PER_OPEN_ORDER} units per open order or under {LOW_STOCK_DAYS} days of stock. Not moving: {SELLING - 1} or fewer open orders "
            f"with more than {FEW_LEFT} in stock.</p>"
        )))
    if products:
        pages.append(("Product performance", (
            "<p class='note'>Orders of the last 60 days. Del. % = delivered out of delivered + returned; parcels on the way "
            "back count as returned.</p>" + _performance(products)
        )))

    sub = f"<p class='sub'>{escape(store_name or '')}{f' &middot; Search: {escape(search)}' if search else ''}</p>"
    flow = " flow" if len(rows) <= SHORT_REPORT else ""
    body = "".join(
        f"<section class='{'' if i else 'first'}{flow}'>{title(text) if not (i and flow) else f'<h1>{text}</h1>'}"
        f"{'' if i else sub + f'<div class=cards>{cards}</div>'}{content}</section>"
        for i, (text, content) in enumerate(pages)
    )
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Marketing Report</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ font-family: Inter, "Segoe UI", Arial, Helvetica, sans-serif; color: #14163a; font-size: 17px; margin: 0; }}
  section {{ break-before: page; page-break-before: always; }}
  section.first, section.flow {{ break-before: auto; page-break-before: auto; }}
  section.flow {{ margin-bottom: 26px; }}
  .top {{ display: flex; justify-content: space-between; align-items: center; }}
  h1 {{ font-size: 29px; margin: 0; }}
  .date {{ text-align: right; font-size: 14px; color: #5b5f80; }}
  .sub {{ margin: 2px 0 0; font-size: 15px; color: #5b5f80; }}
  .cards {{ display: flex; gap: 9px; margin: 14px 0 4px; }}
  .card {{ flex: 1; border-radius: 9px; padding: 9px 11px; }}
  .card strong {{ display: block; font-size: 32px; line-height: 1.1; }}
  .card b {{ display: block; font-size: 15px; }} .card span {{ font-size: 13px; color: #5b5f80; white-space: nowrap; }}
  .card.red {{ background: #fdeae8; }} .card.green {{ background: #e4f4ea; }}
  .card.amber {{ background: #fdf1d8; }} .card.grey {{ background: #ededf4; }}
  .red strong, .red .count {{ color: #b3261e; }} .green strong, .green .count {{ color: #15803d; }}
  .amber strong, .amber .count {{ color: #945f00; }} .grey strong, .grey .count {{ color: #4f5375; }}
  .h {{ display: flex; align-items: center; gap: 9px; font-size: 21px; margin-top: 18px; break-after: avoid; page-break-after: avoid; }}
  .h .count {{ margin-left: auto; font-weight: 700; }}
  .dot {{ width: 14px; height: 14px; border-radius: 50%; background: #4f5375; }}
  .red .dot {{ background: #b3261e; }} .green .dot {{ background: #15803d; }} .amber .dot {{ background: #945f00; }}
  .note {{ margin: 3px 0 6px; font-size: 15px; color: #5b5f80; break-after: avoid; page-break-after: avoid; }}
  table {{ width: 100%; border-collapse: collapse; }}
  thead {{ display: table-header-group; }}
  tr {{ break-inside: avoid; page-break-inside: avoid; }}
  th {{ font-size: 14px; font-weight: 600; color: #5b5f80; text-align: right; vertical-align: bottom; padding: 3px 0 5px 10px; }}
  td {{ text-align: right; padding: 5.5px 0 5.5px 10px; border-top: 1px solid #d9dae8; font-variant-numeric: tabular-nums; }}
  .main th {{ width: 13%; }} .main th.p {{ width: auto; }}
  .p {{ text-align: left; padding-left: 0; overflow-wrap: anywhere; }}
  .zero {{ color: #9a9db5; }} .bad {{ color: #b3261e; font-weight: 700; }}
  .pairs {{ table-layout: fixed; font-size: 16px; }}
  .pairs td {{ width: 40px; }} .pairs td.p {{ width: auto; }} .pairs td.gap {{ width: 26px; border: 0; }}
  .perf {{ table-layout: fixed; font-size: 15px; }} .perf td {{ padding: 4px 0 4px 8px; }} .perf .p {{ padding-left: 0; }}
  .perf td.p {{ white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
  .perf .step {{ text-align: left; padding-left: 14px; font-size: 14px; white-space: nowrap; }} .perf th {{ font-size: 13px; }}
  .perf .g td {{ text-align: left; padding: 9px 0 4px; font-weight: 700; font-size: 16px; }}
  .g {{ break-after: avoid; page-break-after: avoid; }}
  .foot {{ margin: 16px 0 0; font-size: 13px; color: #5b5f80; }}
</style></head>
<body>{body}</body></html>"""
