"use client";

import { useEffect, useState } from "react";
import Modal from "../shared/Modal";
import customersAdminService from "../../services/customersAdminService";
import { formatPakPhone } from "../../lib/formatPhone";
import { formatDate, formatDateTime } from "../../lib/formatDate";
import RatioPill from "./RatioPill";

const RESULT_TONE = {
  Delivered: "bg-green-50 text-green-700",
  Returned: "bg-red-50 text-red-700",
  Returning: "bg-amber-50 text-amber-800",
  Cancelled: "bg-slate-100 text-slate-600",
  "In progress": "bg-blue-50 text-blue-700",
};

function Stat({ label, value, tone = "text-slate-900" }) {
  return (
    <div className="rounded-md border border-surface-border bg-white px-3 py-2">
      <div className="text-[11px] font-medium uppercase tracking-wide text-slate-500">{label}</div>
      <div className={`mt-0.5 text-lg font-semibold ${tone}`}>{value}</div>
    </div>
  );
}

// One customer (a phone number) across every store - super admin only
// (backend oms.customers.customer_detail). Opened from the Customers page
// and from the red delivery ratio in Awaiting Confirmation.
export default function CustomerProfileModal({ phone, onClose }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!phone) return undefined;
    let cancelled = false;
    setData(null);
    setError("");
    customersAdminService
      .get(phone)
      .then((d) => !cancelled && setData(d))
      .catch((err) => !cancelled && setError(err.message || "Failed to load customer"));
    return () => {
      cancelled = true;
    };
  }, [phone]);

  const c = data?.customer;
  return (
    <Modal
      open={Boolean(phone)}
      onClose={onClose}
      width="max-w-5xl"
      title={`Customer · ${formatPakPhone(phone) || phone}`}
      headerRight={c ? <RatioPill stats={c} low={data.low_ratio} good={data.good_ratio} /> : null}
    >
      {error ? <div className="rounded-md bg-red-50 px-3 py-2 text-sm text-red-700">{error}</div> : null}
      {!data && !error ? <p className="py-8 text-center text-sm text-slate-500">Loading…</p> : null}
      {c ? (
        <div className="space-y-5">
          <div className="grid gap-3 text-sm sm:grid-cols-3">
            <div>
              <div className="text-xs text-slate-500">Name{c.names.length > 1 ? "s used" : ""}</div>
              <div className="font-medium text-slate-900">{c.names.join(", ") || "—"}</div>
            </div>
            <div>
              <div className="text-xs text-slate-500">Email</div>
              <div className="break-all text-slate-800">{c.emails.join(", ") || "—"}</div>
            </div>
            <div>
              <div className="text-xs text-slate-500">City</div>
              <div className="text-slate-800">{c.cities.join(", ") || "—"}</div>
            </div>
            <div>
              <div className="text-xs text-slate-500">Phone</div>
              <div className="text-slate-800">{formatPakPhone(c.phone) || c.phone}</div>
            </div>
            <div>
              <div className="text-xs text-slate-500">First order</div>
              <div className="text-slate-800">{formatDate(c.first_order_at) || "—"}</div>
            </div>
            <div>
              <div className="text-xs text-slate-500">Last order</div>
              <div className="text-slate-800">{formatDate(c.last_order_at) || "—"}</div>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2 sm:grid-cols-6">
            <Stat label="Orders" value={c.orders} />
            <Stat label="Delivered" value={c.delivered} tone="text-green-700" />
            <Stat label="Returned" value={c.returned} tone="text-red-700" />
            <Stat label="Cancelled" value={c.cancelled} tone="text-slate-600" />
            <Stat label="In progress" value={c.in_progress} tone="text-blue-700" />
            <Stat
              label="Delivery ratio"
              value={c.ratio === null || c.ratio === undefined ? "New" : `${c.ratio}%`}
              tone={c.low ? "text-red-700" : "text-slate-900"}
            />
          </div>
          <p className="text-xs text-slate-500">
            Delivery ratio = delivered ÷ (delivered + returned). Orders on their way back count as returned; cancelled
            and still-moving orders don&apos;t count.
          </p>

          {data.stores.length > 1 ? (
            <div>
              <h3 className="mb-2 text-sm font-semibold text-slate-800">By store</h3>
              <div className="overflow-x-auto rounded-md border border-surface-border">
                <table className="min-w-full text-sm">
                  <thead className="bg-slate-50 text-left text-xs text-slate-500">
                    <tr>
                      <th className="px-3 py-2">Store</th>
                      <th className="px-3 py-2 text-right">Orders</th>
                      <th className="px-3 py-2 text-right">Delivered</th>
                      <th className="px-3 py-2 text-right">Returned</th>
                      <th className="px-3 py-2 text-right">Cancelled</th>
                      <th className="px-3 py-2">Ratio</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-surface-border">
                    {data.stores.map((s) => (
                      <tr key={s.store_id}>
                        <td className="px-3 py-1.5 text-slate-800">{s.store}</td>
                        <td className="px-3 py-1.5 text-right">{s.orders}</td>
                        <td className="px-3 py-1.5 text-right">{s.delivered}</td>
                        <td className="px-3 py-1.5 text-right">{s.returned}</td>
                        <td className="px-3 py-1.5 text-right">{s.cancelled}</td>
                        <td className="px-3 py-1.5">
                          <RatioPill stats={s} compact low={data.low_ratio} good={data.good_ratio} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          ) : null}

          <div>
            <h3 className="mb-2 text-sm font-semibold text-slate-800">
              Orders{data.orders_shown < c.orders ? ` (latest ${data.orders_shown} of ${c.orders})` : ""}
            </h3>
            <div className="overflow-x-auto rounded-md border border-surface-border">
              <table className="min-w-full text-sm">
                <thead className="bg-slate-50 text-left text-xs text-slate-500">
                  <tr>
                    <th className="px-3 py-2">OMS ID</th>
                    <th className="px-3 py-2">Order</th>
                    <th className="px-3 py-2">Store</th>
                    <th className="px-3 py-2">Date</th>
                    <th className="px-3 py-2 text-right">Amount</th>
                    <th className="px-3 py-2">Courier</th>
                    <th className="px-3 py-2">Result</th>
                    <th className="px-3 py-2">Status / reason</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-surface-border">
                  {data.orders.map((o) => (
                    <tr key={o.id} className="align-top">
                      <td className="whitespace-nowrap px-3 py-1.5 text-slate-700">{o.oms_no ?? "—"}</td>
                      <td className="whitespace-nowrap px-3 py-1.5 text-slate-800">{o.order_number}</td>
                      <td className="px-3 py-1.5 text-slate-700">{o.store}</td>
                      <td className="whitespace-nowrap px-3 py-1.5 text-slate-600">{formatDateTime(o.placed_at)}</td>
                      <td className="whitespace-nowrap px-3 py-1.5 text-right text-slate-800">
                        {Number(o.amount).toLocaleString()}
                      </td>
                      <td className="px-3 py-1.5 text-slate-700">
                        <div>{o.courier || "—"}</div>
                        {o.tracking_number ? <div className="text-xs text-slate-400">{o.tracking_number}</div> : null}
                      </td>
                      <td className="px-3 py-1.5">
                        <span
                          className={`whitespace-nowrap rounded-full px-2 py-0.5 text-xs font-medium ${
                            RESULT_TONE[o.result] || "bg-slate-100 text-slate-600"
                          }`}
                        >
                          {o.result}
                        </span>
                      </td>
                      <td className="px-3 py-1.5 text-xs text-slate-600">
                        <div>{o.status_label}</div>
                        {o.reason ? <div className="text-slate-400">{o.reason}</div> : null}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      ) : null}
    </Modal>
  );
}
