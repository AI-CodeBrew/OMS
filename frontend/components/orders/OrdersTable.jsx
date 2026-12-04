"use client";

import Checkbox from "../shared/Checkbox";
import Dropdown from "../shared/Dropdown";
import TrackingLink from "../shared/TrackingLink";
import FynkTechDispatchTag from "./FynkTechDispatchTag";
import { formatPakPhone } from "../../lib/formatPhone";
import { STATUS_LABELS, cardTab, latestTag } from "./statusConfig";

import { formatDateTime } from "../../lib/formatDate";
import { AdviceOpenBadge } from "./AdviceOpen";
import ReceivingStatus from "./ReceivingStatus";
import RatioPill, { ratioSummary } from "../customers/RatioPill";

// A self-delivered order's courier - shown as its Tracking ID too (no CN).
const SELF_DELIVER = "Self Deliver";
// Badge colours for the Status column, by the same tone the status tabs use.
const TONE_BADGE = {
  blue: "bg-blue-50 text-blue-700",
  amber: "bg-amber-50 text-amber-700",
  indigo: "bg-indigo-50 text-indigo-700",
  green: "bg-green-50 text-green-700",
  red: "bg-red-50 text-red-700",
};

// The tag's colour (backend: oms.services.workflow_tag) - green when it's
// done its step, amber when it waits on someone, red when it went wrong.
const TAG_TONE = {
  Packed: "green",
  Delivered: "green",
  // Assigning Courier, in order: nothing printed -> one of the two printed
  // -> both printed (To be packed) -> scanned (Packed). "Printed Airwaybill"
  // is the old wording of Airwaybill Printed.
  "To be printed": "amber",
  "Airwaybill Printed": "blue",
  "Loadsheet Printed": "blue",
  "Printed Airwaybill": "blue",
  "To be packed": "amber",
  // Update Tag, before any booking - not printed yet (To be packed is).
  "Ready to Pack": "blue",
  // Update Tag: waiting for stock to arrive.
  "Awaiting Stock/China": "amber",
  "Awaiting Stock/Local": "amber",
  "Pending Approval": "amber",
  "City Issue": "amber",
  "Dispatch Issue": "red",
  "Cancelled from Assigning Courier": "red",
  "Courier Change Failed": "red",
  "No City Matched": "red",
  "Stock Not Available": "red",
  "Out for Delivery": "indigo",
  "In Transit": "indigo",
  // Leopards' sheet tags (backend integrations/leopards/status_map.py).
  "Picked by Courier": "indigo",
  "Moving towards Customer City": "indigo",
  "Rider on the Way": "indigo",
  "Waiting for Shipper Advice": "red",
  // Refused, but Leopards hasn't opened a Shipper Advice request (yet).
  "Ready for Return": "amber",
  "Reattempt Requested": "amber",
  "Return Requested": "amber",
  "Moving back to Warehouse": "amber",
  "Awaiting Scan": "amber",
  "Return Received": "green",
  // PostEx's sheet tags (backend integrations/postex/status_map.py).
  Voided: "red",
  "Moving from Courier Hub": "indigo",
  "Re-Attempt": "amber",
  "Hold by Customer": "amber",
  // BarqRaftar's sheet tags (backend integrations/barqraftar/status_map.py).
  "Hold by CS": "amber",
  "Remote Area": "red",
  // Smartlane's sheet tags (backend integrations/smartlane_status_map.py).
  "Not Received by Customer": "red",
  Returned: "red",
  Approved: "indigo",
  New: "blue",
};

function tagTone(order) {
  const tag = order.workflow_tag;
  if (TAG_TONE[tag]) return TAG_TONE[tag];
  // The courier's own word (a failed attempt, a return) or a cancel reason.
  if (order.workflow_card === "undelivered") return "amber";
  if (["return_in_transit", "returned", "cancelled"].includes(order.workflow_card)) return "red";
  return null;
}

// "Out for Delivery · Attempt 2" - from the second attempt on, so a first
// failed attempt and a retry read apart.
function tagText(order) {
  const attempts = order.delivery_attempts || 0;
  // A courier's sheet tag (Leopards) already says which attempt it is.
  if (attempts > 1 && !order.courier_tag && ["dispatched", "undelivered"].includes(order.workflow_card)) {
    return `${order.workflow_tag} · Attempt ${attempts}`;
  }
  return order.workflow_tag;
}

// Fix Cities' mark beside the city (backend oms.city_fixer) - its own badge,
// never the order's tag. "Check needed" only while the order can still be
// changed (Awaiting Confirmation).
function CityFixBadge({ order }) {
  const fix = order.city_fix;
  if (fix === "auto" || fix === "manual") {
    const how = fix === "auto" ? "automatically" : "by hand";
    return (
      <span
        className="mt-0.5 inline-block whitespace-nowrap rounded-full bg-emerald-50 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700"
        title={`City fixed ${how}${order.city_before_fix ? ` - was "${order.city_before_fix}"` : ""}${
          order.city_fix_note ? ` (${order.city_fix_note})` : ""
        }`}
      >
        City Fixed
      </span>
    );
  }
  if (fix === "check" && order.workflow_card === "awaiting_confirmation") {
    return (
      <span
        className="mt-0.5 inline-block whitespace-nowrap rounded-full bg-amber-50 px-1.5 py-0.5 text-[10px] font-medium text-amber-700"
        title={order.city_fix_note || "Fix Cities couldn't be sure - check it in Fix Cities"}
      >
        City check needed
      </span>
    );
  }
  return null;
}

function statusLabel(status) {
  return STATUS_LABELS[status] || String(status || "").replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

// Mirrors oms.services.DISPATCH_REQUESTABLE_STATUSES - the flag only means
// something until a courier booking exists.
const DISPATCH_REQUESTABLE = new Set([
  "new", "pending_cc", "pending_cod", "city_issue", "awaiting_assigning", "awaiting_approval", "approved",
]);

// The truck: a store sent this order to FynkTech. An order the Dispatch
// Hub made itself is marked sent the moment it's created (so the hub
// lists it) - no truck for that one.
function sentByStore(order) {
  if (!order.dispatch_requested_at || !DISPATCH_REQUESTABLE.has(order.status)) return false;
  const gap = new Date(order.dispatch_requested_at) - new Date(order.created_at);
  return !(gap >= 0 && gap < 60 * 1000);
}

// The "R" beside a replacement order's number (see Order.recreate_type).
export function ReplacementMark({ order, onDark = false }) {
  // A Replacement's order ID already ends in R (1025R) - the badge only
  // for older ones numbered otherwise.
  if (order.recreate_type !== "replacement" || /R\d*$/.test(String(order.order_number || ""))) return null;
  return (
    <span
      className={`shrink-0 rounded px-1 text-[11px] font-bold ${
        onDark ? "bg-white text-brand-800" : "bg-orange-100 text-orange-700"
      }`}
      title={
        order.recreated_from_number
          ? `Replacement for order ${order.recreated_from_number}`
          : "Replacement order"
      }
    >
      R
    </span>
  );
}

// "Duplicate": another order of the same store looks like this one placed
// twice - same customer, same products, same total, same order date
// (backend services.get_duplicate_map). Hover names the other order(s).
export function DuplicateMark({ order, onDark = false }) {
  const twins = order.duplicate_of || [];
  if (!twins.length) return null;
  const names = twins.map((t) => `${t.order_number}${t.oms_id ? ` (OMS ${t.oms_id})` : ""}`).join(", ");
  return (
    <span
      className={`shrink-0 rounded px-1 text-[11px] font-bold ${
        onDark ? "bg-red-500 text-white" : "bg-red-100 text-red-700"
      }`}
      title={`Possible duplicate - same customer, products, total and date as ${names}`}
    >
      Duplicate
    </span>
  );
}

// A small ticket symbol beside an order that has any support ticket - amber
// while one is still open, grey once they're all resolved.
export function TicketMark({ order, onDark = false }) {
  const total = order.ticket_count || 0;
  if (!total) return null;
  const open = order.open_ticket_count || 0;
  const tone = onDark
    ? "bg-white text-brand-800"
    : open
      ? "bg-amber-100 text-amber-700"
      : "bg-slate-100 text-slate-500";
  return (
    <span
      className={`inline-flex shrink-0 items-center rounded px-1 py-0.5 ${tone}`}
      title={`${total} ticket${total === 1 ? "" : "s"}${open ? ` (${open} open)` : " - all resolved"}`}
      aria-label="Has tickets"
    >
      <svg viewBox="0 0 20 20" fill="none" className="h-3 w-3" aria-hidden="true">
        <path
          d="M2.5 7.5A1.5 1.5 0 0 1 4 6h12a1.5 1.5 0 0 1 1.5 1.5v1a1.5 1.5 0 0 0 0 3v1A1.5 1.5 0 0 1 16 14H4a1.5 1.5 0 0 1-1.5-1.5v-1a1.5 1.5 0 0 0 0-3v-1Z"
          stroke="currentColor"
          strokeWidth="1.8"
          strokeLinejoin="round"
        />
      </svg>
    </span>
  );
}

export default function OrdersTable({
  orders,
  loading,
  selectedIds,
  onToggleSelect,
  onToggleSelectAll,
  onOpenDetail,
  showStoreColumn = false,
  // Product names of the order's line items (a store's own Orders page,
  // not the Dispatch Hub).
  showProductColumn = false,
  showTransitColumn = false,
  // The courier's own word for where the parcel is (Order.courier_status) -
  // shown on the tabs after dispatch, where several of them share one status.
  showSubStatusColumn = false,
  // Undelivered: the store's Shipper Advice (Reattempt / Return + remarks).
  showShipperAdviceColumn = false,
  // Return in Transit / Returned: the Returns Desk's Receiving Status.
  showReceivingColumn = false,
  // Row ⋮ menu: "Recreate order" - the form then asks Replacement or New
  // order before opening pre-filled from this order.
  onRecreate,
  // The red delivery ratio under the customer's name opens their profile
  // (phone). The ratio itself only ever comes from the backend for the super
  // admin's All Orders / Dispatch Hub, Awaiting Confirmation (customer_ratio).
  onOpenCustomer,
}) {
  const allSelected = orders.length > 0 && orders.every((o) => selectedIds.has(o.id));
  const someSelected = orders.some((o) => selectedIds.has(o.id));
  const columnCount =
    (showStoreColumn ? 17 : 16) +
    (showProductColumn ? 1 : 0) +
    (showTransitColumn ? 1 : 0) +
    (showSubStatusColumn ? 1 : 0) +
    (showShipperAdviceColumn ? 1 : 0) +
    (showReceivingColumn ? 1 : 0);

  return (
    <div className="max-h-[70vh] overflow-auto rounded-lg border border-surface-border bg-white">
      <table className="w-full table-fixed text-left">
        <thead className="sticky top-0 z-10 border-b border-surface-border bg-surface text-[11px] font-medium uppercase tracking-wide text-slate-500">
          <tr>
            <th className="w-10 px-3 py-2">
              <Checkbox
                checked={allSelected}
                indeterminate={someSelected && !allSelected}
                onChange={() => onToggleSelectAll(orders)}
              />
            </th>
            {showStoreColumn ? <th className="w-28 px-3 py-2">Client Name</th> : null}
            {/* Store Name up front - right beside Client Name in the hub. */}
            <th className="w-28 px-3 py-2">Store Name</th>
            <th className="w-16 px-3 py-2">OMS Order ID</th>
            <th className="w-28 px-3 py-2">Store Order ID</th>
            <th className="w-36 px-3 py-2">Date &amp; Time</th>
            <th className="w-40 px-3 py-2">Customer Name</th>
            {showProductColumn ? <th className="w-48 px-3 py-2">Product</th> : null}
            <th className="w-28 px-3 py-2">City</th>
            <th className="w-24 px-3 py-2">Fulfillment</th>
            <th className="w-36 px-3 py-2">Status</th>
            {showSubStatusColumn ? <th className="w-40 px-3 py-2">Sub Status</th> : null}
            <th className="w-40 px-3 py-2">Tag</th>
            {showShipperAdviceColumn ? <th className="w-44 px-3 py-2">Shipper Advice</th> : null}
            {showReceivingColumn ? <th className="w-40 px-3 py-2">Receiving Status</th> : null}
            <th className="w-32 px-3 py-2">Contact</th>
            <th className="w-24 px-3 py-2">Courier</th>
            {showTransitColumn ? <th className="w-24 px-3 py-2">In Transit</th> : null}
            <th className="w-32 px-3 py-2">Tracking ID (CN)</th>
            <th className="w-24 px-3 py-2 text-right">Grand Total</th>
            <th className="w-28 px-3 py-2">Order Type</th>
            <th className="w-10 px-2 py-2" aria-label="Actions" />
          </tr>
        </thead>
        <tbody className="text-sm">
          {loading && orders.length === 0 ? (
            <tr>
              <td colSpan={columnCount} className="px-4 py-6 text-center text-slate-500">
                Loading…
              </td>
            </tr>
          ) : orders.length === 0 ? (
            <tr>
              <td colSpan={columnCount} className="px-4 py-6 text-center text-slate-500">
                No orders in this view.
              </td>
            </tr>
          ) : (
            orders.map((order) => (
              <tr
                key={order.id}
                className="border-b border-surface-border last:border-0 hover:bg-surface/60"
              >
                <td className="px-3 py-1.5">
                  <Checkbox checked={selectedIds.has(order.id)} onChange={() => onToggleSelect(order.id)} />
                </td>
                {showStoreColumn ? (
                  <td className="px-3 py-1.5 text-slate-700">
                    <div className="truncate" title={order.store_name}>
                      {order.store_name || "—"}
                    </div>
                  </td>
                ) : null}
                <td className="px-3 py-1.5 text-slate-700">
                  <div className="truncate" title={order.shop}>
                    {order.shop || "—"}
                  </div>
                </td>
                <td className="px-3 py-1.5 text-slate-700">{order.supabase_order_no ?? "—"}</td>
                {/* The store's order number is what opens the order - the
                    rest of the row stays free for selecting and copying. */}
                <td className="px-3 py-1.5">
                  <div className="flex items-center gap-1">
                    <button
                      type="button"
                      onClick={() => onOpenDetail(order.id)}
                      title={`Open order ${order.order_number}`}
                      className="truncate font-semibold text-brand-600 hover:text-brand-700 hover:underline focus:outline-none focus-visible:underline"
                    >
                      {String(order.order_number ?? "").replace(/^#/, "")}
                    </button>
                    <ReplacementMark order={order} />
                    <DuplicateMark order={order} />
                    <TicketMark order={order} />
                    {sentByStore(order) ? (
                      <span
                        className="shrink-0 rounded bg-amber-100 px-1 text-xs text-amber-700"
                        title={
                          showStoreColumn
                            ? "Store sent this order for FynkTech to dispatch"
                            : "Sent to FynkTech for dispatch"
                        }
                        aria-label="Sent for dispatch"
                      >
                        🚚
                      </span>
                    ) : null}
                  </div>
                </td>
                {/* When the order was placed (Shopify's own time; created in OMS otherwise). */}
                <td className="whitespace-nowrap px-3 py-1.5 text-slate-600">
                  {formatDateTime(order.placed_at || order.created_at) || "—"}
                </td>
                <td className="px-3 py-1.5 text-slate-700">
                  <div className="truncate" title={order.customer_name}>
                    {order.customer_name}
                  </div>
                  {/* Under 30% delivered in all stores - call before approving. */}
                  {order.customer_ratio?.low ? (
                    <button
                      type="button"
                      onClick={() => onOpenCustomer?.(order.customer_ratio.phone)}
                      className="mt-0.5 block"
                    >
                      <RatioPill
                        stats={order.customer_ratio}
                        title={`${ratioSummary(order.customer_ratio)}. Call the customer before approving - click for their orders.`}
                      />
                    </button>
                  ) : null}
                </td>
                {showProductColumn ? (
                  <td className="px-3 py-1.5 text-slate-700">
                    {(() => {
                      const names = (order.items || []).map((i) =>
                        i.quantity > 1 ? `${i.product_name} x ${i.quantity}` : i.product_name
                      );
                      return (
                        <div className="truncate" title={names.join(", ")}>
                          {names.join(", ") || "—"}
                        </div>
                      );
                    })()}
                  </td>
                ) : null}
                <td className="px-3 py-1.5 text-slate-700">
                  <div>{order.city || "—"}</div>
                  <CityFixBadge order={order} />
                </td>
                <td className="px-3 py-1.5 text-slate-700">
                  <div className="capitalize">{order.fulfillment_status}</div>
                  {/* Who ships it - kept off the Courier column, which names
                      only the courier. */}
                  {order.dispatched_by_fynktech ? (
                    <div className="mt-0.5">
                      <FynkTechDispatchTag />
                    </div>
                  ) : null}
                </td>
                <td className="px-3 py-1.5">
                  {/* Only our card (Approved, Assigning Courier, ...) - never
                      the backend status (Ready to Print, ...). */}
                  {(() => {
                    const card = cardTab(order.workflow_card);
                    const label = card ? card.label : statusLabel(order.status);
                    return (
                      <span
                        className={`inline-block max-w-full truncate rounded-full px-2 py-0.5 text-[11px] font-medium ${
                          TONE_BADGE[card?.tone] || "bg-slate-100 text-slate-700"
                        }`}
                        title={label}
                      >
                        {label}
                      </span>
                    );
                  })()}
                  {/* Undelivered: Open for advice / Advice given / Not open
                      yet - on its own line under the status. */}
                  {order.advice_open && order.workflow_card === "undelivered" ? (
                    <div className="mt-0.5">
                      <AdviceOpenBadge order={order} />
                    </div>
                  ) : null}
                </td>
                {/* Sub Status (the courier's own word) right beside Status. */}
                {showSubStatusColumn ? (
                  <td className="px-3 py-1.5 text-slate-700">
                    <div className="truncate" title={order.courier_status || undefined}>
                      {order.courier_status || "—"}
                    </div>
                  </td>
                ) : null}
                {/* Tag sits right after Status: where the order is within
                    its card (To Be Packed, Out for Delivery, the cancel
                    reason, the courier's remark, ...), then the order's own
                    free-form tag. */}
                <td className="px-3 py-1.5">
                  {/* One tag - the latest (statusConfig.latestTag). */}
                  {(() => {
                    const tag = latestTag(order);
                    if (!tag) return <span className="text-slate-300">—</span>;
                    if (tag.own) {
                      return (
                        <span
                          className={`inline-block max-w-full truncate rounded-full px-2 py-0.5 text-[11px] font-medium ${
                            TONE_BADGE[TAG_TONE[tag.text]] || "bg-brand-50 text-brand-700"
                          }`}
                          title={tag.text}
                        >
                          {tag.text}
                        </span>
                      );
                    }
                    return (
                      <span
                        className={`inline-block max-w-full truncate rounded-full px-2 py-0.5 text-[11px] font-medium ${
                          TONE_BADGE[tagTone(order)] || "bg-slate-100 text-slate-700"
                        }`}
                        title={tagText(order)}
                      >
                        {tagText(order)}
                      </span>
                    );
                  })()}
                </td>
                {showShipperAdviceColumn ? (
                  <td className="px-3 py-1.5 text-slate-700">
                    {order.shipper_advice ? (
                      <div
                        className="max-w-[11rem]"
                        title={[order.shipper_advice, order.shipper_advice_remarks].filter(Boolean).join(" - ")}
                      >
                        <span
                          className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                            order.shipper_advice === "Return" ? "bg-red-50 text-red-700" : "bg-emerald-50 text-emerald-700"
                          }`}
                        >
                          {order.shipper_advice}
                        </span>
                        {order.shipper_advice_remarks ? (
                          <div className="mt-0.5 truncate text-xs text-slate-500">{order.shipper_advice_remarks}</div>
                        ) : null}
                      </div>
                    ) : (
                      <span className="text-slate-300">—</span>
                    )}
                  </td>
                ) : null}
                {showReceivingColumn ? (
                  <td className="px-3 py-1.5">
                    <ReceivingStatus order={order} />
                  </td>
                ) : null}
                <td className="px-3 py-1.5 text-slate-500">{formatPakPhone(order.customer_phone) || "—"}</td>
                <td className="px-3 py-1.5 text-slate-700">
                  <div className="truncate">{order.courier_name || "—"}</div>
                </td>
                {showTransitColumn ? (
                  <td className="whitespace-nowrap px-3 py-1.5 font-medium text-red-600">
                    {order.in_transit_days != null
                      ? `${order.in_transit_days} day${order.in_transit_days === 1 ? "" : "s"}`
                      : "—"}
                  </td>
                ) : null}
                <td className="px-3 py-1.5 text-slate-500">
                  <TrackingLink
                    courier={order.courier_name}
                    tracking={order.tracking_number}
                    fallback={order.courier_name === SELF_DELIVER ? SELF_DELIVER : "—"}
                  />
                </td>
                <td className="px-3 py-1.5 text-right font-medium tabular-nums text-slate-900">
                  {/* What the customer pays - total_amount is the items before discounts. */}
                  {order.grand_total ?? order.total_amount}
                </td>
                <td className="px-3 py-1.5 text-slate-700">
                  {order.payment_status === "partially_paid"
                    ? "Partially Paid"
                    : order.payment_gateway === "cod"
                      ? "COD"
                      : "Prepaid"}
                </td>
                <td className="px-2 py-1.5 text-right">
                  {onRecreate ? (
                    <Dropdown
                      align="right"
                      trigger={
                        <button
                          type="button"
                          aria-label="Order actions"
                          className="rounded px-2 py-1 text-slate-400 hover:bg-surface hover:text-slate-700"
                        >
                          ⋮
                        </button>
                      }
                      items={[{ key: "recreate", label: "Recreate order", onClick: () => onRecreate?.(order) }]}
                    />
                  ) : null}
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}
