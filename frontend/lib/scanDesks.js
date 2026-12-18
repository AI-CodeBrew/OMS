import ordersService from "../services/ordersService";
import wmsService from "../services/wmsService";

// "3 good · 1 damaged · 1 lost" - a received parcel's count.
function breakdownText(breakdown) {
  if (!breakdown?.length) return "";
  const t = breakdown.reduce(
    (acc, l) => ({ good: acc.good + l.good, damaged: acc.damaged + l.damaged, lost: acc.lost + l.lost }),
    { good: 0, damaged: 0, lost: 0 }
  );
  return [
    `${t.good} good`,
    t.damaged ? `${t.damaged} damaged` : "",
    t.lost ? `${t.lost} lost` : "",
  ]
    .filter(Boolean)
    .join(" · ");
}

export function describeReturnOutcome(entry) {
  const restocked = entry.restocked || [];
  const missed = entry.not_restocked || [];
  const parts = restocked.map((r) => `${r.sku || r.product_name} +${r.quantity}`);
  // Lines with no stock item to put back on (no SKU, no unique name match).
  if (missed.length) parts.push(`not in inventory: ${missed.join(", ")}`);
  const counted = breakdownText(entry.breakdown);
  const stock = parts.length ? `restocked ${parts.join("; ")}` : "nothing restocked";
  return `Received${counted ? ` (${counted})` : ""} — ${stock}`;
}

// Everything that defines each place a parcel gets scanned, in one spot and
// free of any page, because a paired phone keeps scanning for its desk after
// that desk's panel has been closed or the laptop's page refreshed
// (lib/phoneScanSession.js). ScanPanel takes these same values as its props.
//
// phoneCount marks a desk where a found parcel still needs counting: a phone
// scan opens that count on the phone, and receive() records it.
export const SCAN_DESKS = {
  pack: {
    deskId: "pack",
    title: "Scan to pack",
    hint: "Scan the barcode on the airway bill (or type the tracking or order number). Only orders in Assigning Courier with a tracking number can be packed; a repeat scan is ignored.",
    actionLabel: "Mark Packed",
    fieldLabel: "Tracking or order number",
    onScan: (code) => ordersService.scanPack({ code }),
    renderSuccess: () => "Packed",
  },
  packed: {
    deskId: "packed",
    title: "Scan packed parcel",
    hint: "Only orders sitting in Ready to Pick can be packed. A repeat scan of the same parcel is ignored.",
    actionLabel: "Mark Packed",
    fieldLabel: "Tracking number",
    // Only a courier's tracking number is looked up here (notATrackingNumber).
    trackingOnly: true,
    onScan: (trackingNumber) => wmsService.scanPacked({ trackingNumber }),
    renderSuccess: () => "Packed — moved to Awaiting Dispatched",
  },
  dispatch: {
    deskId: "dispatch",
    title: "Scan to dispatch",
    hint: "Scan or type each order number. Only orders Awaiting Dispatched can be dispatched.",
    actionLabel: "Confirm",
    fieldLabel: "Order number",
    onScan: (orderNumber) => ordersService.scanDispatch({ orderNumber }),
    renderSuccess: () => "Dispatched",
  },
  // The Returns page swaps onScan for one that opens the count popup there.
  returns: {
    deskId: "returns",
    title: "Scan returned parcel",
    // Return in Transit parcels are scanned too (user, 2026-11-26) - the
    // lookup says which card the order is in.
    hint: "Scanning only finds the parcel - nothing is recorded until you confirm its count in the popup.",
    actionLabel: "Check",
    fieldLabel: "Tracking number",
    trackingOnly: true,
    onScan: (trackingNumber) => wmsService.lookupReturn({ trackingNumber }),
    renderSuccess: (entry) =>
      entry.restocked
        ? describeReturnOutcome(entry)
        : entry.card
          ? "Found (" + entry.card + ") — count the items in the popup"
          : "Found — count the items in the popup",
    // orderId: the lookup's order_id, when the caller has it - the exact order,
    // not just its number (several stores can share one in the Dispatch Hub).
    phoneCount: {
      receive: (orderNumber, breakdown, orderId) => wmsService.scanReturn({ orderNumber, orderId, breakdown }),
    },
  },
};

export function describeScanOutcome({ renderSuccess, fieldLabel }, entry) {
  if (entry.success) return renderSuccess?.(entry) || "Done";
  if (entry.reason === "not_found") {
    // Where it looked (backend wms.views._search_scope) - a phone logged in
    // to one store doesn't see another store's parcels.
    const where = entry.searched_in ? ` in ${entry.searched_in}` : "";
    return `No matching order for that ${fieldLabel.toLowerCase()}${where}`;
  }
  return entry.reason;
}

// A code a phone camera read that can't be a courier tracking number (user,
// 2026-12-18: the phone said "no matching order" for parcels that exist).
// A Leopards slip has four codes - the tracking barcode, a QR "CN,code,COD"
// (both fine), the small COD AMOUNT barcode ("3000") and a "Scan To Pay"
// payment QR - and the camera reads whichever it sees first. Tracking numbers
// are never that short (PostEx 14 digits, BarqRaftar AAA + 12, Leopards
// AA + 10), so on a tracking-number desk these are skipped and the camera
// just carries on to the right barcode. Typed codes are never skipped.
export function notATrackingNumber(raw) {
  const text = String(raw || "").trim();
  const code = text.includes(",") ? text.split(",").map((p) => p.trim()).find(Boolean) || "" : text;
  if (/^\d{1,7}$/.test(code)) return true; // an amount, not a tracking number
  if (/^000201/.test(code)) return true; // a payment QR (EMV / Raast)
  if (/^https?:\/\//i.test(code)) return true; // a web link
  if (code.length > 40) return true; // no tracking number is this long
  return false;
}
