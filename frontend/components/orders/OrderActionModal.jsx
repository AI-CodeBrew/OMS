"use client";

import { useEffect, useState } from "react";
import Modal from "../shared/Modal";
import Button from "../shared/Button";
import CityInput from "../shared/CityInput";
import { CANCEL_REASON_OTHER, CANCEL_REASONS, SMARTLANE_LOAD_SHEET_COURIERS } from "./statusConfig";
import ordersService from "../../services/ordersService";
import { AdviceOpenNotice } from "./AdviceOpen";

const FIELD_BY_ACTION = {
  assign_courier: { key: "courier_id", label: "Courier", type: "courier-select" },
  // Suggests the couriers' city list - only those spellings pass.
  resolve_city_issue: { key: "city", label: "Corrected city", type: "city-input" },
  mark_dispatch_issue: { key: "note", label: "Issue note", type: "text" },
  // One of CANCEL_REASONS has to be picked.
  cancel: { key: "reason", label: "Cancellation reason", type: "reason-select" },
  // `options` (the couriers this store can book with) comes from the page.
  change_courier: { key: "courier", label: "New courier", type: "option-select" },
  print_loadsheet: { key: "courier", label: "Courier", type: "smartlane-courier-select" },
  // Fixed choices for Assigning Courier; free-form typing stays on revert.
  update_tag: { key: "tag", label: "Tag", type: "tag-select" },
  // Approved card. `options` (its booking choices) come from the page.
  move_to_assigning: { key: "courier", label: "Courier", type: "option-select" },
  revert_to_confirmation: { key: "tag", label: "Tag (why it goes back)", type: "tag-input" },
  // Undelivered: Reattempt / Return, plus remarks for the courier.
  shipper_advice: { key: "advice", label: "Shipper advice", type: "advice-select" },
};

// Shipper Advice's choices (backend: oms.services.SHIPPER_ADVICES).
const SHIPPER_ADVICES = ["Reattempt", "Return"];

// Update Tag's fixed choices for now. "Ready to Pack", not "To be packed":
// that one is only given by printing in Assigning Courier, and an order
// tagged it here mixed with the printed ones there (user, 2026-11-24).
const UPDATE_TAG_OPTIONS = ["Ready to Pack", "Awaiting Stock/China", "Awaiting Stock/Local"];

const ACTION_TITLES = {
  assign_courier: "Assign courier",
  resolve_city_issue: "Resolve city issue",
  mark_dispatch_issue: "Mark dispatch issue",
  cancel: "Cancel order(s)",
  change_courier: "Change courier",
  print_loadsheet: "Print Load Sheet",
  update_tag: "Update tag",
  move_to_assigning: "Move to Assigning Courier",
  revert_to_confirmation: "Revert to Awaiting Confirmation",
  shipper_advice: "Shipper Advice",
};

// Actions that need no input still get this popup, as a confirm step:
// `result` finishes "N orders will ...". Anything not listed falls back
// to a generic message, so a new action is never run unconfirmed.
const CONFIRM_BY_ACTION = {
  acknowledge: {
    title: "Approve order(s)",
    button: "Approve",
    result:
      "be checked and move to Approved, ready for a courier - an order whose city isn't on the couriers' city list moves to City Issue instead",
  },
  // Assigning Courier's Cancel Booking (backend: oms.services.unbook_for_edit).
  edit_order: {
    title: "Cancel booking",
    button: "Cancel Booking",
    result:
      "have their courier booking cancelled and move back to Awaiting Confirmation, tagged Cancelled from Courier Booking, with a new Store Order ID (1001 becomes 1001-1)",
  },
  confirm: { title: "Confirm order(s)", button: "Confirm", result: "move to Assigning Courier" },
  revert_status: {
    title: "Revert to previous status",
    button: "Revert",
    result: "go back to the status they were in before this one",
  },
  approve: { title: "Approve order(s)", button: "Approve", result: "move to Approved" },
  self_deliver: { title: "Self Deliver", button: "Self Deliver", result: "move to Delivered" },
  revert_cancelled: {
    title: "Revert to Awaiting Confirmation",
    button: "Revert",
    result: 'move back to Awaiting Confirmation, tagged "moved from cancel orders"',
  },
  dispatch: { title: "Dispatch order(s)", button: "Dispatch", result: "be marked Dispatched" },
  cancel_fulfillment: {
    title: "Cancel fulfillment",
    button: "Cancel Fulfillment",
    result: "be marked unfulfilled - the order status doesn't change",
  },
  abandon_booking: {
    title: "Not booked - retry",
    button: "Retry",
    result:
      "be checked with Smartlane, and go back to Assigning Courier if the booking doesn't exist there",
  },
  mark_ready_to_pick: { title: "Ready to Pick", button: "Ready to Pick", result: "move to Ready to Pick" },
  queue_for_dispatch: {
    title: "Awaiting Dispatching",
    button: "Move",
    result: "move to Awaiting Dispatched",
  },
  retry_dispatch: {
    title: "Retry dispatch",
    button: "Retry",
    result: "move back to Awaiting Dispatched",
  },
  mark_delivered: { title: "Mark delivered", button: "Mark Delivered", result: "be marked Delivered" },
  // New orders handled outside OMS - straight to the outcome, no booking
  // and no stock taken (oms.services.set_outcome_by_hand).
  mark_delivered_by_hand: {
    title: "Mark delivered",
    button: "Mark Delivered",
    result: "move from New straight to Delivered (no courier booking, no stock taken)",
  },
  mark_returned_by_hand: {
    title: "Mark returned",
    button: "Mark Returned",
    result: "move from New straight to Returned (no courier booking, no stock taken)",
  },
  mark_dispatched_by_hand: {
    title: "Mark dispatched",
    button: "Mark Dispatched",
    result: "move from New straight to Dispatched (no courier booking, no stock taken)",
  },
  auto_book: {
    title: "Auto Book",
    button: "Book",
    result:
      "be booked with BarqRaftar if their city is spelled exactly as one of BarqRaftar's, else with PostEx if spelled exactly as one of PostEx's - any other stays here, tagged No City Matched",
  },
  push_to_barqraftar: {
    title: "Book with BarqRaftar",
    button: "Book",
    result: "be booked with BarqRaftar",
  },
  barqraftar_ready_for_pickup: {
    title: "Ready for BarqRaftar pickup",
    button: "Confirm",
    result: "be marked ready for BarqRaftar to collect",
  },
  push_to_postex: {
    title: "Book with PostEx",
    button: "Book",
    result: "be booked with PostEx",
  },
  push_to_barqraftar_oms: {
    title: "Book with BarqRaftar (OMS Courier)",
    button: "Book",
    result: "be booked with BarqRaftar through FynkTech's account, from your pickup address",
  },
  push_to_postex_oms: {
    title: "Book with PostEx (OMS Courier)",
    button: "Book",
    result: "be booked with PostEx through FynkTech's account, from your pickup address",
  },
  push_to_leopards: {
    title: "Book with Leopards",
    button: "Book",
    result: "be booked with Leopards",
  },
  push_to_leopards_oms: {
    title: "Book with Leopards (OMS Courier)",
    button: "Book",
    result: "be booked with Leopards through FynkTech's account, under your shipper",
  },
};

// Values of Change Courier's / Move to Assigning Courier's picker that book
// with Leopards - they get the Service dropdown (Overnight / OverLand).
const LEOPARDS_COURIER_VALUES = new Set(["leopards", "leopards_oms", "push_to_leopards", "push_to_leopards_oms"]);

// fromCard: the card the orders are in now - the confirm popup's title.
// currentCourier: Change Courier's "Previous courier" line; currentTag:
// Update Tag's "Previous tag" line; courierReason: Shipper Advice's
// "Courier's reason" line (Leopards' reason for the failed delivery);
// adviceOrders: the orders a Shipper Advice goes to - the warning when the
// courier hasn't opened them for advice (AdviceOpenNotice).
export default function OrderActionModal({ action, couriers, options, count, fromCard, currentCourier, currentTag, courierReason, adviceOrders, onSubmit, onClose, submitting }) {
  const field = action ? FIELD_BY_ACTION[action] : null;
  const [value, setValue] = useState("");
  // Shipper Advice's remarks, beside its dropdown.
  const [remarks, setRemarks] = useState("");
  // Cancel → Other: free-text reason.
  const [otherReason, setOtherReason] = useState("");
  // Update Tag's tags (City Issue uses CityInput).
  const [suggestions, setSuggestions] = useState([]);
  // Book with Leopards: pieces for the orders booked now ("" = Booking
  // Settings' Number of pieces) - integrations.leopards.services.piece_choice.
  const [pieces, setPieces] = useState("");
  // Leopards' service for the orders booked now - "" = Overnight (Leopards'
  // default), "overland" = OverLand (integrations.leopards.services.
  // service_choice). Shown wherever Leopards is the courier picked.
  const [service, setService] = useState("");

  useEffect(() => {
    setValue("");
    setRemarks("");
    setOtherReason("");
    setPieces("");
    setService("");
  }, [action]);

  useEffect(() => {
    if (field?.type !== "tag-input") return;
    let alive = true;
    ordersService
      .getOrderTags()
      .then((names) => alive && setSuggestions(names))
      .catch(() => alive && setSuggestions([]));
    return () => {
      alive = false;
    };
  }, [field?.type]);

  if (!action) return null;

  const orders = `${count} order${count === 1 ? "" : "s"}`;

  if (!field) {
    const confirm = CONFIRM_BY_ACTION[action] || {
      title: action.replace(/_/g, " "),
      button: "Confirm",
      result: "be updated",
    };
    const leopards = action === "push_to_leopards" || action === "push_to_leopards_oms";
    return (
      <Modal open title={fromCard || confirm.title} onClose={onClose}>
        <p className="text-sm text-slate-700">Click to confirm</p>
        {leopards ? (
          <label className="mt-3 block">
            <span className="mb-1 block text-xs font-medium text-slate-700">Service</span>
            <select
              value={service}
              onChange={(e) => setService(e.target.value)}
              className="w-full rounded-md border border-surface-border px-3 py-2 text-sm outline-none focus:border-brand-500"
            >
              <option value="">Overnight (default)</option>
              <option value="overland">OverLand</option>
            </select>
            <span className="mt-1 block text-xs text-slate-500">
              Leopards Express Overnight, or Logistics OverLand (by road) - for the {orders} booked now.
            </span>
          </label>
        ) : null}
        {leopards ? (
          <label className="mt-3 block">
            <span className="mb-1 block text-xs font-medium text-slate-700">Pieces</span>
            <select
              value={pieces}
              onChange={(e) => setPieces(e.target.value)}
              className="w-full rounded-md border border-surface-border px-3 py-2 text-sm outline-none focus:border-brand-500"
            >
              <option value="">As in Booking Settings</option>
              <option value="1">1 piece</option>
              <option value="2">2 pieces</option>
              <option value="3">3 pieces</option>
              <option value="item">One per item</option>
            </select>
            <span className="mt-1 block text-xs text-slate-500">
              For the {orders} booked now. Never more than an order&apos;s items - each piece gets its own
              airway bill (1/3, 2/3, 3/3).
            </span>
          </label>
        ) : null}
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button
            loading={submitting}
            onClick={() =>
              onSubmit(leopards ? { ...(pieces ? { pieces } : {}), ...(service ? { service } : {}) } : {})
            }
          >
            {confirm.button}
          </Button>
        </div>
      </Modal>
    );
  }

  const isCancelOther = field.type === "reason-select" && value === CANCEL_REASON_OTHER;
  const canSubmit =
    field.optional ||
    (isCancelOther ? otherReason.trim().length > 0 : value.trim().length > 0);

  // Change Courier / Move to Assigning Courier with Leopards picked.
  const leopardsPicked = field.type === "option-select" && LEOPARDS_COURIER_VALUES.has(value);

  function submitParams() {
    if (field.type === "advice-select") return { advice: value, remarks };
    if (leopardsPicked && service) return { [field.key]: value, service };
    if (field.type === "reason-select" && value === CANCEL_REASON_OTHER) {
      return { [field.key]: otherReason.trim().slice(0, 255) };
    }
    return { [field.key]: value };
  }

  return (
    <Modal open title={ACTION_TITLES[action] || action} onClose={onClose}>
      <p className="mb-3 text-sm text-slate-500">Applying to {orders}.</p>
      {action === "shipper_advice" ? <AdviceOpenNotice orders={adviceOrders} /> : null}
      {action === "change_courier" ? (
        <div className="mb-3">
          <span className="mb-1 block text-xs font-medium text-slate-700">Previous courier</span>
          <div className="w-full rounded-md border border-surface-border bg-surface px-3 py-2 text-sm text-slate-700">
            {currentCourier || "—"}
          </div>
        </div>
      ) : null}
      {action === "shipper_advice" && courierReason ? (
        <div className="mb-3">
          <span className="mb-1 block text-xs font-medium text-slate-700">Courier&apos;s reason</span>
          <div className="w-full rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900">
            {courierReason}
          </div>
        </div>
      ) : null}
      {action === "update_tag" ? (
        <div className="mb-3">
          <span className="mb-1 block text-xs font-medium text-slate-700">Previous tag</span>
          <div className="w-full rounded-md border border-surface-border bg-surface px-3 py-2 text-sm text-slate-700">
            {currentTag || "—"}
          </div>
        </div>
      ) : null}
      <label className="block">
        <span className="mb-1 block text-xs font-medium text-slate-700">{field.label}</span>
        {field.type === "courier-select" ? (
          <select
            value={value}
            onChange={(e) => setValue(e.target.value)}
            className="w-full rounded-md border border-surface-border px-3 py-2 text-sm outline-none focus:border-brand-500"
          >
            <option value="">Select a courier…</option>
            {(couriers || []).map((c) => (
              <option key={c.id} value={c.id} disabled={c.disabled}>
                {c.name}
              </option>
            ))}
          </select>
        ) : field.type === "reason-select" ? (
          <>
            <select
              value={value}
              onChange={(e) => {
                setValue(e.target.value);
                if (e.target.value !== CANCEL_REASON_OTHER) setOtherReason("");
              }}
              className="w-full rounded-md border border-surface-border px-3 py-2 text-sm outline-none focus:border-brand-500"
            >
              <option value="">Select a reason…</option>
              {CANCEL_REASONS.map((reason) => (
                <option key={reason} value={reason}>
                  {reason}
                </option>
              ))}
              <option value={CANCEL_REASON_OTHER}>Other</option>
            </select>
            {value === CANCEL_REASON_OTHER ? (
              <>
                <span className="mb-1 mt-3 block text-xs font-medium text-slate-700">
                  Write the reason
                </span>
                <textarea
                  value={otherReason}
                  onChange={(e) => setOtherReason(e.target.value)}
                  maxLength={255}
                  rows={3}
                  placeholder="Type the cancellation reason…"
                  className="w-full rounded-md border border-surface-border px-3 py-2 text-sm outline-none focus:border-brand-500"
                />
              </>
            ) : null}
          </>
        ) : field.type === "option-select" ? (
          <>
            <select
              value={value}
              onChange={(e) => setValue(e.target.value)}
              className="w-full rounded-md border border-surface-border px-3 py-2 text-sm outline-none focus:border-brand-500"
            >
              <option value="">Select a courier…</option>
              {(options || []).map((o) => (
                <option key={o.value} value={o.value} disabled={o.disabled}>
                  {o.label}
                </option>
              ))}
            </select>
            {leopardsPicked ? <label className="mt-3 block">
            <span className="mb-1 block text-xs font-medium text-slate-700">Service</span>
            <select
              value={service}
              onChange={(e) => setService(e.target.value)}
              className="w-full rounded-md border border-surface-border px-3 py-2 text-sm outline-none focus:border-brand-500"
            >
              <option value="">Overnight (default)</option>
              <option value="overland">OverLand</option>
            </select>
            <span className="mt-1 block text-xs text-slate-500">
              Leopards Express Overnight, or Logistics OverLand (by road) - for the {orders} booked now.
            </span>
          </label> : null}
            {action === "move_to_assigning" ? (
              <p className="mt-2 text-xs text-slate-500">
                The order is booked with this courier and moves to Assigning Courier.
              </p>
            ) : null}
          </>
        ) : field.type === "smartlane-courier-select" ? (
          <select
            value={value}
            onChange={(e) => setValue(e.target.value)}
            className="w-full rounded-md border border-surface-border px-3 py-2 text-sm outline-none focus:border-brand-500"
          >
            <option value="">Select a courier…</option>
            {SMARTLANE_LOAD_SHEET_COURIERS.map((c) => (
              <option key={c.value} value={c.value} disabled={c.disabled}>
                {c.label}
              </option>
            ))}
          </select>
        ) : field.type === "city-input" ? (
          <>
            <CityInput
              value={value}
              onChange={setValue}
              className="w-full rounded-md border border-surface-border px-3 py-2 text-sm outline-none focus:border-brand-500"
            />
            <p className="mt-2 text-xs text-slate-500">
              Pick the city as the couriers spell it - the order then moves to Approved.
            </p>
          </>
        ) : field.type === "advice-select" ? (
          <>
            <select
              value={value}
              onChange={(e) => setValue(e.target.value)}
              className="w-full rounded-md border border-surface-border px-3 py-2 text-sm outline-none focus:border-brand-500"
            >
              <option value="">Select advice…</option>
              {SHIPPER_ADVICES.map((advice) => (
                <option key={advice} value={advice}>
                  {advice}
                </option>
              ))}
            </select>
            <span className="mb-1 mt-3 block text-xs font-medium text-slate-700">Remarks</span>
            <textarea
              value={remarks}
              onChange={(e) => setRemarks(e.target.value)}
              maxLength={255}
              rows={3}
              placeholder="e.g. Customer available after 5 PM, call before delivery"
              className="w-full rounded-md border border-surface-border px-3 py-2 text-sm outline-none focus:border-brand-500"
            />
          </>
        ) : field.type === "tag-select" ? (
          <>
            <select
              value={value}
              onChange={(e) => setValue(e.target.value)}
              className="w-full rounded-md border border-surface-border px-3 py-2 text-sm outline-none focus:border-brand-500"
            >
              <option value="">Select a tag…</option>
              {UPDATE_TAG_OPTIONS.map((tag) => (
                <option key={tag} value={tag}>
                  {tag}
                </option>
              ))}
            </select>
            <p className="mt-2 text-xs text-slate-500">
              Replaces the order&apos;s tag. The status doesn&apos;t change.
            </p>
          </>
        ) : field.type === "tag-input" ? (
          <>
            <input
              value={value}
              onChange={(e) => setValue(e.target.value)}
              list="order-tag-names"
              maxLength={100}
              placeholder="Pick a tag or type a new one…"
              className="w-full rounded-md border border-surface-border px-3 py-2 text-sm outline-none focus:border-brand-500"
            />
            <datalist id="order-tag-names">
              {suggestions.map((name) => (
                <option key={name} value={name} />
              ))}
            </datalist>
            <p className="mt-2 text-xs text-slate-500">
              The order goes back to Awaiting Confirmation with this tag, to be checked and approved again.
            </p>
          </>
        ) : (
          <input
            value={value}
            onChange={(e) => setValue(e.target.value)}
            className="w-full rounded-md border border-surface-border px-3 py-2 text-sm outline-none focus:border-brand-500"
          />
        )}
      </label>
      <div className="mt-4 flex justify-end gap-2">
        <Button variant="secondary" onClick={onClose}>
          Cancel
        </Button>
        <Button
          disabled={!canSubmit}
          loading={submitting}
          onClick={() => onSubmit(submitParams())}
        >
          Apply
        </Button>
      </div>
    </Modal>
  );
}
