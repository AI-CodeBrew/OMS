"use client";

import { useCallback, useEffect, useState } from "react";
import SearchBox from "../../../../components/shared/SearchBox";
import Pagination from "../../../../components/shared/Pagination";
import RatioPill from "../../../../components/customers/RatioPill";
import CustomerProfileModal from "../../../../components/customers/CustomerProfileModal";
import customersAdminService from "../../../../services/customersAdminService";
import tenantsService from "../../../../services/tenantsService";
import { formatPakPhone } from "../../../../lib/formatPhone";
import { formatDate } from "../../../../lib/formatDate";

const RATIO_OPTIONS = [
  { value: "", label: "Any delivery ratio" },
  { value: "low", label: "Under 30% (red)" },
  { value: "mid", label: "30% – 69%" },
  { value: "good", label: "70% and more" },
  { value: "new", label: "New (no delivered / returned yet)" },
];
const MIN_ORDER_OPTIONS = [
  { value: "", label: "Any number of orders" },
  { value: "2", label: "2+ orders" },
  { value: "3", label: "3+ orders" },
  { value: "5", label: "5+ orders" },
  { value: "10", label: "10+ orders" },
];

function SortHeader({ field, label, ordering, onSort, align = "left" }) {
  const active = ordering.replace(/^-/, "") === field;
  const desc = ordering.startsWith("-");
  return (
    <th className={`px-3 py-2 ${align === "right" ? "text-right" : ""}`}>
      <button
        type="button"
        onClick={() => onSort(active && desc ? field : `-${field}`)}
        className={`inline-flex items-center gap-1 font-medium hover:text-slate-800 ${active ? "text-slate-800" : ""}`}
      >
        {label}
        {active ? <span aria-hidden="true">{desc ? "▼" : "▲"}</span> : null}
      </button>
    </th>
  );
}

// Super admin only: every customer (one per phone number) across all stores,
// with their orders and delivery ratio (backend oms.customers).
export default function CustomersPage() {
  const [search, setSearch] = useState("");
  const [q, setQ] = useState("");
  const [ratio, setRatio] = useState("");
  const [store, setStore] = useState("");
  const [minOrders, setMinOrders] = useState("");
  const [ordering, setOrdering] = useState("-last_order");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(50);
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [stores, setStores] = useState([]);
  const [openPhone, setOpenPhone] = useState(null);

  useEffect(() => {
    tenantsService
      .listOrganizations()
      .then((d) => setStores((d.organizations || []).filter((o) => !o.is_platform)))
      .catch(() => {});
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const result = await customersAdminService.list({
        q,
        ratio,
        store,
        min_orders: minOrders,
        ordering,
        page,
        page_size: pageSize,
      });
      setData(result);
      setError("");
    } catch (err) {
      setError(err.message || "Failed to load customers");
    } finally {
      setLoading(false);
    }
  }, [q, ratio, store, minOrders, ordering, page, pageSize]);

  useEffect(() => {
    load();
  }, [load]);

  // Any filter change starts again from page 1.
  const changeFilter = (setter) => (value) => {
    setter(value);
    setPage(1);
  };

  const rows = data?.results || [];
  const summary = data?.summary;

  return (
    <div>
      <div>
        <h1 className="text-2xl font-semibold text-slate-900">Customers</h1>
        <p className="mt-1 text-sm text-slate-500">
          Every customer by phone number, across all stores. Delivery ratio = delivered ÷ (delivered + returned) -
          orders on their way back count as returned; cancelled and still-moving orders don&apos;t count. Under{" "}
          {summary?.low_ratio ?? 30}% shows red in Awaiting Confirmation (All Orders and Dispatch Hub).
        </p>
      </div>

      {summary ? (
        <div className="mt-4 grid gap-3 sm:grid-cols-3">
          <div className="rounded-lg border border-surface-border bg-white px-4 py-3">
            <div className="text-xs font-medium uppercase tracking-wide text-slate-500">Customers</div>
            <div className="mt-1 text-2xl font-semibold text-slate-900">{summary.customers.toLocaleString()}</div>
          </div>
          <button
            type="button"
            onClick={() => changeFilter(setRatio)(ratio === "low" ? "" : "low")}
            className={`rounded-lg border px-4 py-3 text-left ${
              ratio === "low" ? "border-red-300 bg-red-50" : "border-surface-border bg-white hover:bg-red-50/50"
            }`}
          >
            <div className="text-xs font-medium uppercase tracking-wide text-red-600">
              Under {summary.low_ratio}% delivered
            </div>
            <div className="mt-1 text-2xl font-semibold text-red-700">{summary.low.toLocaleString()}</div>
          </button>
          <div className="rounded-lg border border-surface-border bg-white px-4 py-3">
            <div className="text-xs font-medium uppercase tracking-wide text-slate-500">
              Orders with an unreadable phone
            </div>
            <div className="mt-1 text-2xl font-semibold text-slate-700">
              {summary.unreadable_orders.toLocaleString()}
            </div>
            <div className="text-xs text-slate-400">Not counted for any customer</div>
          </div>
        </div>
      ) : null}

      {error ? <div className="mt-4 rounded-md bg-red-50 px-3 py-2 text-sm text-red-700">{error}</div> : null}

      <div className="mt-4 rounded-lg border border-surface-border bg-white">
        <div className="flex flex-wrap items-center gap-2 border-b border-surface-border p-3">
          <SearchBox
            value={search}
            onChange={setSearch}
            onSearch={(term) => {
              setQ(term);
              setPage(1);
            }}
            suggestions={rows.flatMap((r) => [r.name, r.phone])}
            placeholder="Phone, name or email"
          />
          <select
            value={ratio}
            onChange={(e) => changeFilter(setRatio)(e.target.value)}
            className="rounded-md border border-surface-border px-2 py-2 text-sm outline-none focus:border-brand-500"
          >
            {RATIO_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </select>
          <select
            value={store}
            onChange={(e) => changeFilter(setStore)(e.target.value)}
            className="rounded-md border border-surface-border px-2 py-2 text-sm outline-none focus:border-brand-500"
          >
            <option value="">All stores</option>
            {stores.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name}
              </option>
            ))}
          </select>
          <select
            value={minOrders}
            onChange={(e) => changeFilter(setMinOrders)(e.target.value)}
            className="rounded-md border border-surface-border px-2 py-2 text-sm outline-none focus:border-brand-500"
          >
            {MIN_ORDER_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </select>
          {store ? (
            <span className="text-xs text-slate-500">Customers who ordered from this store - numbers cover all stores.</span>
          ) : null}
        </div>

        <div className="overflow-x-auto">
          <table className="min-w-full text-sm">
            <thead className="bg-slate-50 text-left text-xs text-slate-500">
              <tr>
                <th className="px-3 py-2">Name</th>
                <th className="px-3 py-2">Phone</th>
                <th className="px-3 py-2">Email</th>
                <SortHeader field="stores" label="Stores" ordering={ordering} onSort={changeFilter(setOrdering)} align="right" />
                <SortHeader field="orders" label="Orders" ordering={ordering} onSort={changeFilter(setOrdering)} align="right" />
                <SortHeader field="delivered" label="Delivered" ordering={ordering} onSort={changeFilter(setOrdering)} align="right" />
                <SortHeader field="returned" label="Returned" ordering={ordering} onSort={changeFilter(setOrdering)} align="right" />
                <SortHeader field="cancelled" label="Cancelled" ordering={ordering} onSort={changeFilter(setOrdering)} align="right" />
                <SortHeader field="ratio" label="Delivery ratio" ordering={ordering} onSort={changeFilter(setOrdering)} />
                <SortHeader field="last_order" label="Last order" ordering={ordering} onSort={changeFilter(setOrdering)} />
              </tr>
            </thead>
            <tbody className="divide-y divide-surface-border">
              {loading && !rows.length ? (
                <tr>
                  <td colSpan={10} className="px-4 py-8 text-center text-slate-500">
                    Loading…
                  </td>
                </tr>
              ) : !rows.length ? (
                <tr>
                  <td colSpan={10} className="px-4 py-8 text-center text-slate-500">
                    No customer matches.
                  </td>
                </tr>
              ) : (
                rows.map((r) => (
                  <tr
                    key={r.phone}
                    onClick={() => setOpenPhone(r.phone)}
                    className={`cursor-pointer hover:bg-slate-50 ${loading ? "opacity-60" : ""}`}
                  >
                    <td className="max-w-[14rem] truncate px-3 py-2 font-medium text-slate-900" title={r.name}>
                      {r.name || "—"}
                    </td>
                    <td className="whitespace-nowrap px-3 py-2 text-slate-700">{formatPakPhone(r.phone) || r.phone}</td>
                    <td className="max-w-[14rem] truncate px-3 py-2 text-slate-600" title={r.email}>
                      {r.email || "—"}
                    </td>
                    <td className="px-3 py-2 text-right text-slate-700">{r.stores}</td>
                    <td className="px-3 py-2 text-right font-medium text-slate-900">{r.orders}</td>
                    <td className="px-3 py-2 text-right text-green-700">{r.delivered}</td>
                    <td className="px-3 py-2 text-right text-red-700">{r.returned}</td>
                    <td className="px-3 py-2 text-right text-slate-500">{r.cancelled}</td>
                    <td className="px-3 py-2">
                      <RatioPill stats={r} compact low={summary?.low_ratio} good={summary?.good_ratio} />
                    </td>
                    <td className="whitespace-nowrap px-3 py-2 text-slate-600">{formatDate(r.last_order_at)}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>

        <div className="border-t border-surface-border px-3 py-2">
          <Pagination
            page={page}
            pageSize={pageSize}
            count={data?.count || 0}
            onPageChange={setPage}
            onPageSizeChange={(size) => {
              setPageSize(size);
              setPage(1);
            }}
            maxPageSize={200}
            itemLabel="customers"
          />
        </div>
      </div>

      <CustomerProfileModal phone={openPhone} onClose={() => setOpenPhone(null)} />
    </div>
  );
}
