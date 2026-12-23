"use client";

import usePageAccess from "../../../lib/usePageAccess";
import { useCallback, useEffect, useState } from "react";
import ticketsService from "../../../services/ticketsService";
import Button from "../../../components/shared/Button";
import SearchBox from "../../../components/shared/SearchBox";
import Pagination from "../../../components/shared/Pagination";
import CreateTicketDialog from "../../../components/tickets/CreateTicketDialog";
import TicketDetailDialog from "../../../components/tickets/TicketDetailDialog";
import TicketsTable from "../../../components/tickets/TicketsTable";
import { TICKET_STATUSES, TICKET_STATUS_LABEL } from "../../../components/tickets/ticketStatus";
import { useLeftWithSearch, useRememberedData, useRememberedState, useSearchState } from "../../../lib/pageMemory";

// Two views, picked from the dropdown: "My Tickets" (the default) -
// deliberately every ticket *this user* raised, not every ticket in the
// org - and "By Admin", the ones FynkTech's super admin raised for this
// store (see TicketViewSet.get_queryset on the backend). An order's own
// Tickets tab is where org-wide visibility for one order lives.
const VIEWS = [
  { value: "mine", label: "My Tickets", hint: "Every support ticket you've raised, and the conversation with our team." },
  { value: "admin", label: "By Admin", hint: "Tickets our team has raised for your store." },
];

export default function TicketsPage() {
  const { canWrite } = usePageAccess("tickets");
  // Back to this page: view, filters, page and the last tickets as they
  // were left - shown at once, refreshed quietly (user, 2026-11-24).
  const { recall, remember } = useRememberedData("tickets");
  // The search box is empty on every visit (user, 2026-12-22); the page
  // starts at 1 again if the page was left mid-search.
  const [search, setSearch] = useSearchState("search");
  const [appliedSearch, setAppliedSearch] = useSearchState("appliedSearch");
  const leftWithSearch = useLeftWithSearch();
  const [view, setView] = useRememberedState("view", "mine");
  const [status, setStatus] = useRememberedState("status", "");
  const [page, setPage] = useRememberedState("page", 1, (p) => (leftWithSearch ? 1 : p));
  const [pageSize, setPageSize] = useRememberedState("pageSize", 10);
  const viewKey = [view, appliedSearch, status, page, pageSize].join("|");
  const [arrival] = useState(() => recall()?.[viewKey] || null);
  const [tickets, setTickets] = useState(() => arrival?.tickets || []);
  const [count, setCount] = useState(() => arrival?.count || 0);
  const [loading, setLoading] = useState(() => !arrival);
  const [error, setError] = useState("");
  const [creating, setCreating] = useState(false);
  const [viewing, setViewing] = useState(null);

  const load = useCallback(async () => {
    const cached = recall()?.[viewKey];
    if (cached) {
      setTickets(cached.tickets);
      setCount(cached.count);
    } else {
      setLoading(true);
    }
    setError("");
    try {
      const data = await ticketsService.list({
        scope: view === "admin" ? "admin" : undefined,
        q: appliedSearch,
        status,
        page,
        page_size: pageSize,
      });
      setTickets(data.results || []);
      setCount(data.count || 0);
      remember({ ...(recall() || {}), [viewKey]: { tickets: data.results || [], count: data.count || 0 } });
    } catch (err) {
      setError(err.message || "Failed to load tickets");
    } finally {
      setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [view, appliedSearch, status, page, pageSize]);

  useEffect(() => {
    load();
  }, [load]);

  const hasFilters = Boolean(appliedSearch || status);

  return (
    <div>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold text-slate-900" title={VIEWS.find((v) => v.value === view).hint}>Tickets</h1>
        </div>
        {canWrite ? <Button onClick={() => setCreating(true)}>New ticket</Button> : null}
      </div>

      <div className="mt-2 flex flex-wrap items-center gap-2 py-2">
        <select
          value={view}
          onChange={(e) => {
            setPage(1);
            setView(e.target.value);
          }}
          className="rounded-md border border-brand-300 bg-brand-50 px-3 py-2 text-sm font-medium text-brand-800 outline-none focus:border-brand-500"
        >
          {VIEWS.map((v) => (
            <option key={v.value} value={v.value}>
              {v.label}
            </option>
          ))}
        </select>

        <SearchBox
          value={search}
          onChange={setSearch}
          onSearch={(term) => {
            setPage(1);
            setAppliedSearch(term);
          }}
          suggestions={tickets.flatMap((t) => [t.ticket_number, t.order_number, t.category, t.sub_category])}
          placeholder="Search ticket no., category, order…"
          className="w-full sm:w-auto"
          inputClassName="w-full sm:w-72"
        />

        <select
          value={status}
          onChange={(e) => {
            setPage(1);
            setStatus(e.target.value);
          }}
          className="rounded-md border border-surface-border px-3 py-2 text-sm outline-none focus:border-brand-500"
        >
          <option value="">All statuses</option>
          {TICKET_STATUSES.map((s) => (
            <option key={s} value={s}>
              {TICKET_STATUS_LABEL[s]}
            </option>
          ))}
        </select>
      </div>

      {error ? (
        <p className="mb-3 rounded-md bg-red-50 px-3 py-2 text-sm text-red-700">{error}</p>
      ) : null}

      <TicketsTable
        tickets={tickets}
        loading={loading}
        emptyText={
          hasFilters
            ? "No tickets match these filters."
            : view === "admin"
              ? "Our team hasn't raised any tickets for your store."
              : "No tickets yet - raise one from an order, or with New ticket."
        }
        onOpen={setViewing}
      />

      {tickets.length > 0 ? (
        <Pagination
          page={page}
          pageSize={pageSize}
          count={count}
          itemLabel="tickets"
          onPageChange={setPage}
          onPageSizeChange={(size) => {
            setPageSize(size);
            setPage(1);
          }}
        />
      ) : null}

      <CreateTicketDialog
        open={creating}
        onClose={() => setCreating(false)}
        onCreated={() => {
          setCreating(false);
          setPage(1);
          // A new ticket is the user's own - land on My Tickets to show it.
          if (view === "mine") load();
          else setView("mine");
        }}
      />
      <TicketDetailDialog ticket={viewing} open={Boolean(viewing)} onClose={() => setViewing(null)} />
    </div>
  );
}
