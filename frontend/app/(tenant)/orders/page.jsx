"use client";

import useOrderNav from "../../../components/orders/useOrderNav";
import usePageAccess from "../../../lib/usePageAccess";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import dynamic from "next/dynamic";
import ordersService from "../../../services/ordersService";
import { connectOrdersSocket } from "../../../lib/ordersSocket";
import {
  dashboardPresetKeys,
  getCachedCounts,
  getCachedOrdersList,
  invalidateViewCache,
  isOrdersListFresh,
  ordersListKey,
  setCachedCounts,
  setCachedOrdersList,
  unfilteredListsAreWarm,
  viewCacheToken,
} from "../../../lib/viewCache";
import { scheduleWarmupInBackground, warmupViewsInBackground } from "../../../lib/warmupViews";
import couriersService from "../../../services/couriersService";
import integrationsService from "../../../services/integrationsService";
import dispatchHubAdminService from "../../../services/dispatchHubAdminService";
import storesService from "../../../services/storesService";
import useAuthStore from "../../../store/authStore";
import useLoadingStore from "../../../store/loadingStore";
import { useEffectiveUser } from "../../../store/authStore";
import Button from "../../../components/shared/Button";
import Pagination from "../../../components/shared/Pagination";
import OrderStatusTabs from "../../../components/orders/OrderStatusTabs";
import OrdersToolbar from "../../../components/orders/OrdersToolbar";
import OrdersTable from "../../../components/orders/OrdersTable";
import OrderFieldFilters, { activeFilterCount, FIELD_FILTER_KEYS } from "../../../components/orders/OrderFieldFilters";
import CsvExportButton from "../../../components/orders/CsvExportButton";
import DateRangeFilter from "../../../components/orders/DateRangeFilter";
import { useDateFilterStore } from "../../../store/dateFilterStore";
import {
  ACTIONS_BY_STATUS,
  latestTag,
  ASSIGNING_COURIER_ACTIONS,
  ASSIGNING_PRINT_ACTIONS,
  MOVE_TO_ASSIGNING,
  withMoveToAssigning,
  ASSIGNING_COURIER_TAB,
  BOOKING_ACCOUNTS,
  EDITABLE_STATUSES,
  SMARTLANE_LOAD_SHEET_COURIERS,
  STATUS_LABELS,
  STATUS_TABS,
  cardTab,
  connectedBookingAccounts,
  isBookingAccountCourier,
  orderInTab,
} from "../../../components/orders/statusConfig";
// BarqRaftar's own service/status-store/action-list - kept inside its own
// feature folder rather than the shared services/ files above; see that
// folder for everything else BarqRaftar.
import barqraftarService from "../integrations/barq-raftar/_lib/barqraftarService";
import useBarqRaftarStatusStore from "../integrations/barq-raftar/_lib/barqraftarStatusStore";
import { withBarqRaftarActions } from "../integrations/barq-raftar/_lib/orderActions";
// PostEx's own service/status-store/action-list - same arrangement as
// BarqRaftar's just above, kept inside integrations/postex/.
import postexService from "../integrations/postex/_lib/postexService";
import usePostExStatusStore from "../integrations/postex/_lib/postexStatusStore";
import { withPostExActions } from "../integrations/postex/_lib/orderActions";
// Leopards' own, same arrangement again - integrations/leopards/.
import leopardsService from "../integrations/leopards/_lib/leopardsService";
import useLeopardsStatusStore from "../integrations/leopards/_lib/leopardsStatusStore";
import { withLeopardsActions } from "../integrations/leopards/_lib/orderActions";
import { forOrdersBookingAccounts } from "../../../components/orders/orderBookingAccount";
import { useLeftWithSearch, useRememberedState, useSearchState } from "../../../lib/pageMemory";

// Modals/panels only ever render once opened (each returns null while
// closed) - loading them on demand instead of bundling them into the
// initial page load keeps the Orders page's first paint lean, since most
// visits never touch most of these.
const OrderActionModal = dynamic(() => import("../../../components/orders/OrderActionModal"), {
  ssr: false,
});
const StockShortageModal = dynamic(() => import("../../../components/orders/StockShortageModal"), {
  ssr: false,
});
const AirwayBillFilterModal = dynamic(() => import("../../../components/orders/AirwayBillFilterModal"), {
  ssr: false,
});
const NewOrderModal = dynamic(() => import("../../../components/orders/NewOrderModal"), {
  ssr: false,
});
const ImportOrdersModal = dynamic(() => import("../../../components/orders/ImportOrdersModal"), {
  ssr: false,
});
const ImportNewOrdersModal = dynamic(
  () => import("../../../components/orders/ImportNewOrdersModal"),
  { ssr: false }
);
const OrderDetailPanel = dynamic(() => import("../../../components/orders/OrderDetailPanel"), {
  ssr: false,
});
const PrintByCourierModal = dynamic(() => import("../../../components/orders/PrintByCourierModal"), {
  ssr: false,
});
const CreateTicketDialog = dynamic(() => import("../../../components/tickets/CreateTicketDialog"), {
  ssr: false,
});
const ScanPackModal = dynamic(() => import("../../../components/orders/ScanPackModal"), {
  ssr: false,
});
const FixCitiesModal = dynamic(() => import("../../../components/orders/FixCitiesModal"), {
  ssr: false,
});
const OrderShopifyPushModal = dynamic(() => import("../../../components/orders/OrderShopifyPushModal"), {
  ssr: false,
});
const CustomerProfileModal = dynamic(() => import("../../../components/customers/CustomerProfileModal"), {
  ssr: false,
});

// store: comma-separated store ids; product: a JSON array of product names
// (a name can contain a comma) - both Dispatch Hub only, set by
// the Filters popup (OrderFieldFilters). f_*: its other fields,
// each a JSON array.
const EMPTY_FILTERS = {
  city: "", courier_id: "", gateway: "", date_from: "", date_to: "", store: "", product: "", dispatch_requested: "",
  f_oms_id: "", f_store_order_id: "", f_customer: "", f_phone: "", f_tracking: "",
  f_shop: "", f_city: "", f_province: "", f_courier: "", f_tag: "", f_city_fix: "", f_receiving: "",
};
// "critical" is time-dependent rather than a status an order is moved into,
// so the backend never caches it or includes it in the warmup - leave it
// out of the "is every tab warm" check, and out of the list cache below.
const CRITICAL_TAB = "critical";
const TAB_STATUSES = STATUS_TABS.map((tab) => tab.value).filter((v) => v !== CRITICAL_TAB);

// Which couriers this store has connected - asked again at most every
// COURIER_STATUS_TTL_MS per store, not on every visit to Orders (five
// requests each time). They only change on the Integrations pages, which
// update the BarqRaftar/PostEx/Leopards stores themselves.
const COURIER_STATUS_TTL_MS = 2 * 60 * 1000;
const courierStatusMemo = { store: null, at: 0, smartlane: false, omsCourier: false };
const IN_TRANSIT_STATUSES = new Set(["dispatched"]);
// Assigning Courier's two prints, the same for the Hub and a store (see
// availableActions). Each one covers every courier - the Hub's courier by
// courier in one PDF, a store's through PrintByCourierModal - so they replace
// the couriers' own print actions, whatever the order's status.
const ASSIGNING_HIDDEN_ACTIONS = new Set([
  "print_loadsheet",
  "print_airway_bill",
  "print_barqraftar_labels",
  "print_barqraftar_loadsheet",
  "print_postex_airway_bill",
  "print_postex_loadsheet",
  "barqraftar_ready_for_pickup",
  "mark_dispatch_issue",
  "cancel_fulfillment",
]);

// Tabs from booking on - where the courier's own word for where the parcel
// is (its Sub Status) tells apart orders that share one of our statuses.
const SUB_STATUS_TABS = new Set([
  "card:assigning_courier", "card:dispatched", "card:undelivered", "card:delivered",
  "card:return_in_transit", "card:returned", "card:cancelled", CRITICAL_TAB,
  "booking_pending", "ready_to_print", "ready_to_pick", "awaiting_dispatched",
  "dispatched", "out_for_delivery", "attempt", "delivered", "cancelled", "returned",
]);

// The list cache key for the page's state - the same key load() uses
// (queryParams there is {status, search, search_field, ...filters}).
function listKeyFor(activeStatus, appliedSearch, appliedFilters, page, pageSize) {
  return ordersListKey({
    status: activeStatus === "all" ? undefined : activeStatus,
    page,
    pageSize,
    filters: { search: appliedSearch || undefined, ...appliedFilters },
  });
}

function isPlainTabQuery(queryParams) {
  return (
    !queryParams.search &&
    !queryParams.city &&
    !queryParams.courier_id &&
    !queryParams.gateway &&
    !queryParams.date_from &&
    !queryParams.date_to &&
    !queryParams.store &&
    !queryParams.product &&
    !queryParams.dispatch_requested &&
    // The Filters popup's fields.
    FIELD_FILTER_KEYS.every((k) => !queryParams[k])
  );
}

// Patches one order in/out of/within `list` - a pure function (no state
// reads/writes) so a whole WebSocket batch can be folded over one fresh
// `prev` inside a single setOrders updater, rather than each item risking
// acting on a stale array if several land in the same flush.
function applyPatchToList(list, freshOrder, view) {
  const onCriticalTab = view.activeStatus === CRITICAL_TAB;
  // The Critical tab holds Dispatched (In Transit) orders: one stays while
  // it is still Dispatched, and leaves once the courier moves it on (Out for
  // Delivery, Delivered, ...). A pushed row has no age (in_transit_days
  // comes only with the tab's own list), so the row's existing one is kept,
  // and nothing is ever inserted - whether a new arrival is 3 days old is
  // for the next reload to say.
  const matchesTab = onCriticalTab
    ? IN_TRANSIT_STATUSES.has(freshOrder.status)
    : orderInTab(freshOrder, view.activeStatus);
  const noOtherFilters =
    !view.appliedSearch && Object.values(view.appliedFilters).every((v) => !v);
  const idx = list.findIndex((o) => o.id === freshOrder.id);

  if (idx !== -1) {
    if (matchesTab) {
      const next = list.slice();
      // A pushed row has no customer delivery ratio (only the list asks for
      // it) - keep the one the row had while the phone is the same.
      const kept =
        freshOrder.customer_ratio == null &&
        list[idx].customer_ratio &&
        freshOrder.customer_phone === list[idx].customer_phone
          ? { ...freshOrder, customer_ratio: list[idx].customer_ratio }
          : freshOrder;
      next[idx] = onCriticalTab
        ? { ...kept, in_transit_days: list[idx].in_transit_days }
        : kept;
      return { list: next, delta: 0 };
    }
    const next = list.slice();
    next.splice(idx, 1);
    return { list: next, delta: -1 };
  }
  // Only insert the narrow, unambiguous case - page 1, this tab, no
  // search/city/courier/gateway/date filter active. Anything more (mid
  // pagination, filters applied) would need replicating the backend's full
  // filter matching client-side just to decide, which isn't worth the risk
  // of drifting out of sync - it shows up on the next reload there instead,
  // same as before this existed.
  if (matchesTab && !onCriticalTab && view.page === 1 && noOtherFilters) {
    return { list: [freshOrder, ...list].slice(0, view.pageSize), delta: 1 };
  }
  return { list, delta: 0 };
}

// How many order numbers each kind of failure lists before "+N more".
const FAILURE_NUMBERS_SHOWN = 5;

// The bulk-action endpoint reports per-order outcomes with HTTP 200, so
// rejections have to be pulled out of the body and shown explicitly - short,
// grouped by what went wrong: "City Issue: #1403, #1406" (user, 2026-12-11:
// a small red line, not a long one). numberFor(id) names an order the answer
// gives only by its id (Auto Book's unmatched cities) - never the raw id.
function describeFailures(failed, numberFor = () => "") {
  const groups = new Map();
  failed.forEach((r) => {
    const label = r.error || "Failed";
    const group = groups.get(label) || { numbers: [], unnamed: 0 };
    const number = r.order_number || numberFor(r.order_id);
    if (number) group.numbers.push(number);
    else group.unnamed += 1;
    groups.set(label, group);
  });
  return Array.from(groups, ([label, { numbers, unnamed }]) => {
    const shown = numbers.slice(0, FAILURE_NUMBERS_SHOWN);
    const more = numbers.length - shown.length + unnamed;
    const parts = [];
    if (shown.length) parts.push(shown.join(", "));
    if (more) parts.push(shown.length ? `+${more} more` : `${more} order${more === 1 ? "" : "s"}`);
    return `${label}: ${parts.join(" ")}`;
  }).join(" · ");
}

// A booking's batches (one per store) - "" when it made none.
function describeBatches(batches) {
  if (!batches?.length) return "";
  const parts = batches.map(
    (b) => `${b.batch_number} (${b.order_count} order${b.order_count === 1 ? "" : "s"})`
  );
  return `Batch ${parts.join(", ")} created - print its airway bill and load sheet here or from Batch History.`;
}

export default function OrdersPage() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const beginLoading = useLoadingStore((s) => s.begin);
  const endLoading = useLoadingStore((s) => s.end);
  const user = useEffectiveUser();

  const [activeStatus, setActiveStatusState] = useState(() => searchParams.get("status") || "all");
  // Filters, page and page size come back as they were left on Back
  // (lib/pageMemory) - the tab is already in the URL. The search box is
  // empty on every visit (user, 2026-12-22), and the page number starts at
  // 1 again when the page was left with a search on. A dashboard card's
  // link opens clean: exactly that card's orders.
  const [openedFromCard] = useState(() => searchParams.get("from") === "dashboard");
  const [search, setSearch] = useSearchState("search");
  const [appliedSearch, setAppliedSearch] = useSearchState("appliedSearch");
  const leftWithSearch = useLeftWithSearch();
  const [filtersOpen, setFiltersOpen] = useState(false);
  // A dashboard card links here with its date range (and its statuses as
  // the tab) - read once on arrival; after that the date filter is the
  // user's to change.
  // Otherwise it opens on the session's shared date filter
  // (store/dateFilterStore), whichever screen it was picked on.
  const setSessionRange = useDateFilterStore((s) => s.setRange);
  const [initialRange] = useState(() => {
    const linked = searchParams.has("date_from") || searchParams.has("date_to");
    const shared = useDateFilterStore.getState();
    return linked
      ? { date_from: searchParams.get("date_from") || "", date_to: searchParams.get("date_to") || "" }
      : { date_from: shared.dateFrom, date_to: shared.dateTo };
  });
  // Remembered too, except the dates: those always follow the dashboard
  // link or the session's shared date filter, as before.
  // low_ratio belonged to the removed "Low delivery ratio only" button (user,
  // 2026-12-05) - dropped if a remembered view still carries it, so nobody is
  // left with a hidden filter they can't switch off.
  const withArrivalDates = (f) => {
    const { low_ratio: _removed, ...kept } = f || {};
    return { ...EMPTY_FILTERS, ...(openedFromCard ? {} : kept), ...initialRange };
  };
  const [filters, setFilters] = useRememberedState("filters", EMPTY_FILTERS, withArrivalDates);
  const [appliedFilters, setAppliedFilters] = useRememberedState(
    "appliedFilters", EMPTY_FILTERS, withArrivalDates
  );
  const fromDashboard = searchParams.get("from") === "dashboard";
  const dashboardGroup = searchParams.get("group") || "";

  const [page, setPage] = useRememberedState("page", 1, (p) => (openedFromCard || leftWithSearch ? 1 : p));
  const [pageSize, setPageSize] = useRememberedState("pageSize", 10);
  // Back (or the sidebar) to a list already seen: its last rows are on the
  // very first paint - no empty table, no spinner, no jump (user,
  // 2026-11-24). load() then refreshes them quietly.
  const [arrivalList] = useState(() =>
    activeStatus === CRITICAL_TAB
      ? null
      : getCachedOrdersList(listKeyFor(activeStatus, appliedSearch, appliedFilters, page, pageSize))
  );
  const [orders, setOrders] = useState(() => arrivalList?.orders || []);
  const [orderCount, setOrderCount] = useState(() => arrivalList?.orderCount || 0);
  const [counts, setCounts] = useState(() => getCachedCounts());
  const [couriers, setCouriers] = useState([]);
  const [smartlaneConnected, setSmartlaneConnected] = useState(false);
  const [omsCourierConnected, setOmsCourierConnected] = useState(false);
  const [loading, setLoading] = useState(() => !arrivalList);
  const [error, setError] = useState("");
  // "Batch B-000123 created - 8 orders" after a courier booking.
  const [notice, setNotice] = useState("");
  const [selectedIds, setSelectedIds] = useState(new Set());

  const [newOrderOpen, setNewOrderOpen] = useState(false);
  // The order a row's "Recreate order" copies into the Manual Order form.
  const [recreateFrom, setRecreateFrom] = useState(null);
  const [importOpen, setImportOpen] = useState(false);
  const [importOrdersOpen, setImportOrdersOpen] = useState(false);
  // Push to Shopify - OMS edits / cancels waiting for Shopify: {count, connected}.
  const [shopifyPending, setShopifyPending] = useState(null);
  const [shopifyPushOpen, setShopifyPushOpen] = useState(false);
  // Set further down (it needs the page's access); an order change refreshes
  // the button's number through it.
  const refreshShopifyPending = useRef(() => {});
  const [hubStoreOptions, setHubStoreOptions] = useState(null);
  // This store is on the Dispatch Hub, so it may send orders to FynkTech to ship.
  const [inDispatchHub, setInDispatchHub] = useState(false);
  const [pendingAction, setPendingAction] = useState(null); // { action, orderIds }
  const [airwayBillFilterOrders, setAirwayBillFilterOrders] = useState(null);
  // { kind: "loadsheet" | "airway_bill", orders } - the bulk print buttons'
  // "which courier?" picker.
  const [printRequest, setPrintRequest] = useState(null);
  // Set when a push-to-Smartlane was rejected for lack of stock - holds the
  // per-order shortage detail plus the ids to retry with force=true.
  const [stockShortfall, setStockShortfall] = useState(null);
  const [detailOrderId, setDetailOrderId] = useState(null);
  // The details panel's previous / next arrows step through this list.
  const orderNav = useOrderNav(orders, detailOrderId, setDetailOrderId);
  // The open order's row in this list - the panel shows it at once and
  // refreshes it quietly (OrderDetailPanel's initialOrder).
  const detailRow = useMemo(
    () => (detailOrderId ? orders.find((o) => o.id === detailOrderId) || null : null),
    [orders, detailOrderId]
  );
  // An Assigning Courier action started from an order's details (Cancel
  // Order, Change Courier, Cancel Booking) closes the details to run here;
  // once it's done (or the popup is cancelled) they reopen on the same
  // order - its › arrow then goes on to the next one still in the list.
  const resumeDetailRef = useRef(null);
  // Edit Order opens the order straight into Edit once its booking is cancelled.
  const [detailStartEditing, setDetailStartEditing] = useState(false);
  const [scanOpen, setScanOpen] = useState(false);
  const [ticketOrder, setTicketOrder] = useState(null);
  // Fix Cities (Awaiting Confirmation): the popup's request, and the
  // button's counts - {need_check, fixed}.
  const [fixCitiesRequest, setFixCitiesRequest] = useState(null);
  const [cityFixCounts, setCityFixCounts] = useState(null);
  const [cityFixTick, setCityFixTick] = useState(0);
  // The customer (phone) whose profile is open - from the red delivery ratio.
  const [customerPhone, setCustomerPhone] = useState(null);
  const reloadTimer = useRef(null);
  const loadGen = useRef(0);
  // Read by the WebSocket patch callbacks below, which need the *current*
  // tab/page/filters at the moment a message arrives but must not force the
  // socket effect to reconnect every time the user changes any of them (see
  // that effect's dependency array).
  const viewRef = useRef({ activeStatus, page, pageSize, appliedSearch, appliedFilters });
  useEffect(() => {
    viewRef.current = { activeStatus, page, pageSize, appliedSearch, appliedFilters };
  }, [activeStatus, page, pageSize, appliedSearch, appliedFilters]);

  // The contextual sidebar links to /orders?status=... - stay in sync when
  // navigation changes the URL externally (not just on first mount).
  useEffect(() => {
    setActiveStatusState(searchParams.get("status") || "all");
  }, [searchParams]);

  function setActiveStatus(status) {
    setActiveStatusState(status);
    const params = new URLSearchParams(searchParams.toString());
    if (status === "all") params.delete("status");
    else params.set("status", status);
    // Picking a tab leaves the dashboard card's view (its label would no
    // longer be true); the date filter it set stays as the user's filter.
    params.delete("group");
    params.delete("date_from");
    params.delete("date_to");
    router.replace(`/orders${params.toString() ? `?${params.toString()}` : ""}`);
  }

  const queryParams = useMemo(
    () => ({
      status: activeStatus === "all" ? undefined : activeStatus,
      search: appliedSearch || undefined,
      // One box searches order no., customer, phone, product, SKU,
      // tracking and city at once (backend: search_field "all").
      search_field: appliedSearch ? "all" : undefined,
      ...appliedFilters,
    }),
    [activeStatus, appliedSearch, appliedFilters]
  );

  // Newest order first - by when it was placed (Shopify's own date),
  // falling back to when it reached OMS.
  const sortedOrders = useMemo(
    () =>
      [...orders].sort(
        (a, b) =>
          new Date(b.placed_at || b.created_at || 0).getTime() -
          new Date(a.placed_at || a.created_at || 0).getTime()
      ),
    [orders]
  );

  // A pushed counts frame is one store's unfiltered counts - right only for
  // a single store's plain view. The Dispatch Hub (several stores) or any
  // filter re-fetches its own counts instead of taking it.
  const pushedCountsFitRef = useRef(true);
  const queryParamsRef = useRef(queryParams);
  // The Dispatch Hub caches nothing (backend warmup is a no-op there).
  const isHubRef = useRef(Boolean(user?.isDispatchHub));
  useEffect(() => {
    isHubRef.current = Boolean(user?.isDispatchHub);
  }, [user?.isDispatchHub]);
  useEffect(() => {
    queryParamsRef.current = queryParams;
    pushedCountsFitRef.current = !user?.isDispatchHub && isPlainTabQuery(queryParams);
  }, [queryParams, user?.isDispatchHub]);
  const countsTimer = useRef(null);

  // Any filter change invalidates the current page - and the selection:
  // it's kept across pages of the same list (pick 10 here, 10 on the next
  // page...), but not carried into a different tab, search or filter.
  // Not on arrival, though: Back brings the remembered page back.
  const seenQuery = useRef(null);
  useEffect(() => {
    const signature = JSON.stringify(queryParams);
    if (seenQuery.current === null || seenQuery.current === signature) {
      seenQuery.current = signature;
      return;
    }
    seenQuery.current = signature;
    setPage(1);
    setSelectedIds(new Set());
  }, [queryParams]);

  // The first load after the page opens (Back, the sidebar, a link): rows
  // already cached are shown at once and then refreshed quietly, since
  // orders may have changed while this page was closed.
  const arrivingRef = useRef(true);

  const load = useCallback(async (opts = {}) => {
    const gen = ++loadGen.current;
    const force = opts.force === true;
    const arriving = arrivingRef.current;
    arrivingRef.current = false;
    const plain = isPlainTabQuery(queryParams);
    const cacheable = queryParams.status !== CRITICAL_TAB;
    const key = ordersListKey({
      status: queryParams.status,
      page,
      pageSize,
      filters: queryParams,
    });
    // This view's cache as it is now - a reply that comes back after
    // switching store / Hub is never stored under the other one.
    const token = viewCacheToken();
    setError("");

    const alreadyWarm = plain && unfilteredListsAreWarm(pageSize, TAB_STATUSES);
    const cachedList = !force && cacheable ? getCachedOrdersList(key) : null;
    if (cachedList) {
      // Its last rows at once - the table never empties.
      setOrders(cachedList.orders);
      setOrderCount(cachedList.orderCount);
      const cachedCounts = getCachedCounts();
      if (cachedCounts && plain) setCounts(cachedCounts);
      setLoading(false);
      // Nothing to fetch: a store's warm tabs (live updates keep them
      // current while this page is open) or a filtered view seen this
      // visit. Arriving, the Hub (no warmup), or rows an order change made
      // out of date (lib/viewCache): refreshed quietly below.
      if (!arriving && !isHubRef.current && isOrdersListFresh(key) && (alreadyWarm || !plain)) return;
    } else if (!force) {
      setOrders([]);
      setOrderCount(0);
      if (plain && !alreadyWarm) setCounts(null);
      setLoading(true);
    }

    try {
      // Fetch only the tab actually on screen, then paint. This used to
      // await warmupViews() first, which loads all 17 status tabs in one
      // backend request - fine once warm, but on a cold Redis it is ~51
      // sequential queries and the user stared at a spinner for the whole
      // thing before seeing a single row.
      const [orderData, countData] = await Promise.all([
        ordersService.list({ ...queryParams, page, page_size: pageSize }),
        ordersService.counts(queryParams),
      ]);
      if (gen !== loadGen.current) return;
      const nextOrders = orderData.results || [];
      const nextCount = orderData.count || 0;
      setOrders(nextOrders);
      setOrderCount(nextCount);
      setCounts(countData);
      if (cacheable) setCachedOrdersList(key, { orders: nextOrders, orderCount: nextCount }, token);
      if (plain) setCachedCounts(countData, token);
    } catch (err) {
      if (gen !== loadGen.current) return;
      setError(err.message || "Failed to load orders");
    } finally {
      if (gen === loadGen.current) setLoading(false);
    }

    // The other tabs still get warmed - just after the user has something
    // to look at rather than before. After a change (force): one warmup
    // once the clicking settles. Never in the Hub (the backend has none).
    if (!isHubRef.current && !(plain ? alreadyWarm : unfilteredListsAreWarm(pageSize, TAB_STATUSES))) {
      if (force) scheduleWarmupInBackground({ pageSize, dashKeys: dashboardPresetKeys() });
      else warmupViewsInBackground({ pageSize, dashKeys: dashboardPresetKeys() });
    } else if (!isHubRef.current && plain && force) {
      scheduleWarmupInBackground({ pageSize, dashKeys: dashboardPresetKeys() });
    }
  }, [queryParams, page, pageSize]);

  const reloadAfterChange = useCallback(() => {
    invalidateViewCache();
    refreshShopifyPending.current();
    return load({ force: true });
  }, [load]);

  // Applies every order a WebSocket flush carried, without refetching -
  // used when the push already included fresh rows (see the socket effect
  // below). Identity never changes (only reads viewRef/uses stable setState
  // functions) so it's safe to list in that effect's deps.
  const applyOrderPatches = useCallback((freshOrders) => {
    const view = viewRef.current;
    let totalDelta = 0;
    setOrders((prev) => {
      let next = prev;
      for (const freshOrder of freshOrders) {
        const result = applyPatchToList(next, freshOrder, view);
        next = result.list;
        totalDelta += result.delta;
      }
      return next;
    });
    if (totalDelta !== 0) {
      setOrderCount((c) => Math.max(0, c + totalDelta));
    }
  }, []);

  // The backend's WebSocket push carries the per-status counts only - the
  // Critical count changes with the clock, not with orders, so it is kept
  // from the last fetch rather than wiped by each push.
  const applyCountsPatch = useCallback((counts) => {
    const critical = counts.critical ?? getCachedCounts()?.critical;
    const merged = critical === undefined ? counts : { ...counts, critical };
    setCounts((prev) =>
      merged.critical === undefined && prev?.critical !== undefined
        ? { ...merged, critical: prev.critical }
        : merged
    );
    setCachedCounts(merged);
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    if (!user?.isDispatchHub) return;
    if (user?.isOrgAllStores) {
      // An organization's "All stores": the stores of its organization this
      // login can open (the backend lists exactly these).
      storesService
        .list()
        .then((stores) => {
          const current = stores.find((s) => s.is_current);
          setHubStoreOptions(
            stores
              .filter((s) => !current || s.organization_id === current.organization_id)
              .map((s) => ({ id: s.id, name: s.name }))
          );
        })
        .catch(() => {});
      return;
    }
    dispatchHubAdminService
      .listStores({ allStores: Boolean(useAuthStore.getState().actingStore?.allStores) })
      .then((stores) =>
        setHubStoreOptions(stores.map((s) => ({ id: s.id, name: s.name, store_code: s.store_code })))
      )
      .catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [user?.isDispatchHub, user?.isOrgAllStores]);

  useEffect(() => {
    if (user?.isDispatchHub) return;
    ordersService.isInDispatchHub().then(setInDispatchHub).catch(() => {});
  }, [user?.isDispatchHub]);

  useEffect(() => {
    couriersService.list().then(setCouriers).catch(() => {});
    const store = `${user?.organization_id || ""}|${user?.isDispatchHub ? "hub" : ""}`;
    if (
      courierStatusMemo.store === store &&
      Date.now() - courierStatusMemo.at < COURIER_STATUS_TTL_MS &&
      useBarqRaftarStatusStore.getState().loaded &&
      usePostExStatusStore.getState().loaded &&
      useLeopardsStatusStore.getState().loaded
    ) {
      setSmartlaneConnected(courierStatusMemo.smartlane);
      setOmsCourierConnected(courierStatusMemo.omsCourier);
      return;
    }
    courierStatusMemo.store = store;
    courierStatusMemo.at = Date.now();
    integrationsService
      .getSmartlaneStatus()
      .then((d) => {
        courierStatusMemo.smartlane = Boolean(d.connected);
        setSmartlaneConnected(Boolean(d.connected));
      })
      .catch(() => {
        courierStatusMemo.at = 0;
      });
    integrationsService
      .getOmsCourierOnboarding()
      .then((d) => {
        courierStatusMemo.omsCourier = Boolean(d.live);
        setOmsCourierConnected(Boolean(d.live));
      })
      .catch(() => {
        courierStatusMemo.at = 0;
      });
    barqraftarService
      .getStatus()
      .then((d) => useBarqRaftarStatusStore.getState().setStatus(d))
      .catch(() => {});
    postexService
      .getStatus()
      .then((d) => usePostExStatusStore.getState().setStatus(d))
      .catch(() => {});
    leopardsService
      .getStatus()
      .then((d) => useLeopardsStatusStore.getState().setStatus(d))
      .catch(() => {});
  }, []);

  // Live updates: the backend pushes a message here the moment an order is
  // created/updated (Shopify webhook, manual edit, status change, ...)
  // instead of us waiting for a manual click/reload. See lib/ordersSocket.js
  // and backend/core/{consumers,realtime}.py.
  //
  // Each flush is a batch of frames (ordersSocket.js coalesces bursts, not
  // individual pushes). A frame that already carries a fresh `order` (and
  // usually `counts`) - status changes, tracking-only updates - gets patched
  // in place with no refetch. Anything else (new orders, or the backend's
  // own failure fallback when it couldn't serialize a row) still falls back
  // to the original debounced full reload, unchanged.
  useEffect(() => {
    const cleanup = connectOrdersSocket((batch) => {
      const patchable = [];
      let latestCounts = null;
      let needsFullReload = false;

      for (const frame of batch) {
        if (frame?.order) {
          patchable.push(frame.order);
          if (frame.counts) latestCounts = frame.counts;
        } else {
          needsFullReload = true;
        }
      }

      if (patchable.length > 0) applyOrderPatches(patchable);
      if (latestCounts && pushedCountsFitRef.current) {
        applyCountsPatch(latestCounts);
      } else if (latestCounts) {
        clearTimeout(countsTimer.current);
        countsTimer.current = setTimeout(() => {
          ordersService.counts(queryParamsRef.current).then(setCounts).catch(() => {});
        }, 500);
      }

      if (needsFullReload) {
        clearTimeout(reloadTimer.current);
        reloadTimer.current = setTimeout(() => {
          reloadAfterChange();
        }, 300);
      }
    });
    return () => {
      clearTimeout(reloadTimer.current);
      clearTimeout(countsTimer.current);
      cleanup();
    };
  }, [reloadAfterChange, applyOrderPatches, applyCountsPatch]);

  function onToggleSelect(id) {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  // This page's checkbox: adds this page's orders to the selection, or -
  // when they're all already in it - takes just them out. Other pages'
  // picks stay.
  function onToggleSelectAll(visibleOrders) {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      const allSelected = visibleOrders.length > 0 && visibleOrders.every((o) => prev.has(o.id));
      visibleOrders.forEach((o) => (allSelected ? next.delete(o.id) : next.add(o.id)));
      return next;
    });
  }

  // Every order seen on any page of this list, so selected orders from
  // other pages still count for which actions are offered (the list only
  // holds the page on screen). Freshest copy wins.
  const seenOrders = useRef(new Map());
  useEffect(() => {
    seenOrders.current = new Map();
  }, [queryParams]);
  const selectedOrders = useMemo(() => {
    orders.forEach((o) => seenOrders.current.set(o.id, o));
    return Array.from(selectedIds)
      .map((id) => seenOrders.current.get(id))
      .filter(Boolean);
  }, [orders, selectedIds]);
  // An order's number from the rows seen here - for a failure the server
  // names only by id (see describeFailures).
  const orderNumberFor = (id) =>
    (seenOrders.current.get(id) || orders.find((o) => o.id === id))?.order_number || "";

  const barqraftarConnected = useBarqRaftarStatusStore((s) => s.connected);
  const barqraftarOmsConnected = useBarqRaftarStatusStore((s) => s.omsConnected);
  const postexConnected = usePostExStatusStore((s) => s.connected);
  const postexOmsConnected = usePostExStatusStore((s) => s.omsConnected);
  const leopardsConnected = useLeopardsStatusStore((s) => s.connected);
  const leopardsOmsConnected = useLeopardsStatusStore((s) => s.omsConnected);

  // Memoized so OrderDetailPanel gets a stable prop between renders. The
  // per-org "is X connected" checks these come from don't mean anything
  // for the Dispatch Hub (no single org to check) - booking there always
  // offers both and lets the per-order push fail with a clear reason for
  // whichever store hasn't actually connected that account (see
  // push_order_to_smartlane).
  const bookingAccounts = useMemo(
    () =>
      user?.isDispatchHub
        ? connectedBookingAccounts({ smartlaneConnected: true, omsCourierConnected: true })
        : connectedBookingAccounts({ smartlaneConnected, omsCourierConnected }),
    [user?.isDispatchHub, smartlaneConnected, omsCourierConnected]
  );

  // All Orders is for looking only - no actions on the list or in an order
  // opened from it; changes are made from the order's own status card.
  // A role with Read only on this page can't change anything anywhere here.
  const { canWrite: canEditOrders } = usePageAccess("oms.orders");
  // One store's own orders only - not the Dispatch Hub or an org's All stores.
  const showShopifyPush = canEditOrders && !user?.isDispatchHub && !user?.isOrgAllStores;
  const loadShopifyPending = useCallback(() => {
    if (!showShopifyPush) return;
    ordersService
      .shopifyPending({ countOnly: true })
      .then(setShopifyPending)
      .catch(() => {});
  }, [showShopifyPush]);
  refreshShopifyPending.current = loadShopifyPending;
  useEffect(() => {
    loadShopifyPending();
  }, [loadShopifyPending]);
  const viewOnly = activeStatus === "all" || !canEditOrders;

  // Fix Cities sits on the Awaiting Confirmation card (and its own
  // statuses, e.g. City Issue opened from the Dashboard).
  const onAwaitingConfirmation =
    activeStatus === "card:awaiting_confirmation" ||
    (activeStatus !== "all" &&
      !activeStatus.startsWith("card:") &&
      activeStatus.split(",").every((s) => EDITABLE_STATUSES.has(s.trim())));
  const showFixCities = onAwaitingConfirmation && !viewOnly;
  // Customers' delivery ratio (red pill under 30%, click for their orders):
  // the super admin's All Orders / Dispatch Hub only - never a store, never a
  // single store opened by the super admin, never an organization's "All
  // stores" (user, 2026-12-04). The backend sends the ratio only there too.
  // Its explanation line and "Low delivery ratio only" button were removed
  // (user, 2026-12-05).
  const showCustomerRatio =
    onAwaitingConfirmation && user?.role === "super_admin" && Boolean(user?.isDispatchHub) && !user?.isOrgAllStores;
  useEffect(() => {
    if (!showFixCities) return undefined;
    let cancelled = false;
    ordersService
      .fixCitiesReview(queryParams, { countOnly: true })
      .then((c) => !cancelled && setCityFixCounts(c))
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [showFixCities, queryParams, orderCount, cityFixTick]);

  const availableActions = useMemo(() => {
    if (selectedOrders.length === 0 || viewOnly) return [];
    // Each courier's own actions are only offered when a selected order was
    // booked with it. Where the plain Print Loadsheet / Print Airway Bill are
    // on offer they already ask which courier (see PrintByCourierModal), so
    // the couriers' own copies of those documents are left out as duplicates;
    // in statuses without the plain ones (Ready to Pick, ...) they stay.
    const actionsFor = (status) =>
      forOrdersBookingAccounts(
        withLeopardsActions(
          status,
          withPostExActions(
            status,
            withBarqRaftarActions(
              status, ACTIONS_BY_STATUS[status] || [], barqraftarConnected, barqraftarOmsConnected
            ),
            postexConnected,
            postexOmsConnected
          ),
          leopardsConnected,
          leopardsOmsConnected
        ),
        selectedOrders,
        ["print_loadsheet", "print_airway_bill"]
      );
    // Booking Pending and Awaiting Dispatched list orders of more than one
    // status (Ready to Print beside them) - a mixed selection gets the
    // actions every one of its statuses offers.
    const keyOf = (a) => a.key || a.action;
    const [first, ...rest] = Array.from(new Set(selectedOrders.map((o) => o.status))).map(actionsFor);
    const actions = rest.reduce(
      (common, list) => common.filter((a) => list.some((b) => keyOf(b) === keyOf(a))),
      first
    );
    const covered = new Set();
    if (actions.some((a) => a.action === "print_airway_bill")) {
      covered.add("print_barqraftar_labels").add("print_postex_airway_bill").add("print_leopards_airway_bill");
    }
    if (actions.some((a) => a.action === "print_loadsheet")) {
      covered.add("print_barqraftar_loadsheet").add("print_postex_loadsheet").add("print_leopards_loadsheet");
      // Ready to Print's bulk list stays at its five plain actions; a
      // courier's pickup notice is still on each order's own menu.
      covered.add("barqraftar_ready_for_pickup");
    }
    // Shipper Advice: only when every selected order is in Undelivered.
    if (!selectedOrders.every((o) => o.workflow_card === "undelivered")) covered.add("shipper_advice");
    const plain = actions.filter((a) => !covered.has(a.action));
    // All in Assigning Courier: the two prints, its own Cancel / Change Courier /
    // Edit Order, then what else the statuses offer (Not booked - retry,
    // Retry dispatch, ...), whichever status each order has. Manual Ready to
    // Pick / Dispatch aren't offered from this card.
    if (selectedOrders.every((o) => o.workflow_card === "assigning_courier")) {
      const hidden = new Set(["cancel", "mark_ready_to_pick", "dispatch"]);
      return [
        ...ASSIGNING_PRINT_ACTIONS,
        ...ASSIGNING_COURIER_ACTIONS,
        ...plain.filter((a) => !hidden.has(a.action) && !ASSIGNING_HIDDEN_ACTIONS.has(a.action)),
      ];
    }
    return withMoveToAssigning(plain);
  }, [
    selectedOrders,
    viewOnly,
    barqraftarConnected,
    barqraftarOmsConnected,
    postexConnected,
    postexOmsConnected,
    leopardsConnected,
    leopardsOmsConnected,
  ]);

  // Whether any order on screen has a status action at all - with nothing
  // selected, a tab without any (Dispatched, Delivered, ...) shows Raise
  // ticket in place of an Actions menu (OrdersToolbar).
  const tabHasActions = useMemo(
    () =>
      !viewOnly &&
      orders.some(
        (o) =>
          (ACTIONS_BY_STATUS[o.status] || []).length > 0 ||
          o.workflow_card === "assigning_courier"
      ),
    [orders, viewOnly]
  );

  // Change Courier's picker: every courier this store can book with right
  // now. Values are the backend's CHANGE_COURIER_TARGETS keys.
  const changeCourierOptions = useMemo(
    () => [
      ...bookingAccounts.map((a) => ({ value: a.id, label: a.name })),
      ...(barqraftarConnected ? [{ value: "barqraftar", label: "BarqRaftar" }] : []),
      ...(barqraftarOmsConnected ? [{ value: "barqraftar_oms", label: "BarqRaftar (OMS Courier)" }] : []),
      ...(postexConnected ? [{ value: "postex", label: "PostEx" }] : []),
      ...(postexOmsConnected ? [{ value: "postex_oms", label: "PostEx (OMS Courier)" }] : []),
      ...(leopardsConnected ? [{ value: "leopards", label: "Leopards" }] : []),
      ...(leopardsOmsConnected ? [{ value: "leopards_oms", label: "Leopards (OMS Courier)" }] : []),
    ],
    [
      bookingAccounts,
      barqraftarConnected,
      barqraftarOmsConnected,
      postexConnected,
      postexOmsConnected,
      leopardsConnected,
      leopardsOmsConnected,
    ]
  );

  // Why the Actions menu is empty, so it says so instead of opening blank:
  // a status with no actions (Delivered, Cancelled, ...) or a mix of
  // statuses with none in common.
  const noActionsReason = useMemo(() => {
    if (selectedOrders.length === 0 || availableActions.length > 0) return "";
    if (viewOnly) return "All Orders is view only - open a status card to make changes";
    const labels = Array.from(new Set(selectedOrders.map((o) => STATUS_LABELS[o.status] || o.status)));
    return labels.length === 1
      ? `No actions for ${labels[0]} orders`
      : `No action fits all of: ${labels.join(", ")} - select orders of one status`;
  }, [selectedOrders, availableActions, viewOnly]);

  // The couriers the picker offers: whichever this org can print for.
  const printAccounts = useMemo(
    () => [
      ...bookingAccounts.map((a) => a.id),
      ...(barqraftarConnected || barqraftarOmsConnected ? ["barqraftar"] : []),
      ...(postexConnected || postexOmsConnected ? ["postex"] : []),
      ...(leopardsConnected || leopardsOmsConnected ? ["leopards"] : []),
    ],
    [
      bookingAccounts,
      barqraftarConnected,
      barqraftarOmsConnected,
      postexConnected,
      postexOmsConnected,
      leopardsConnected,
      leopardsOmsConnected,
    ]
  );

  // fromBulk: the toolbar/selection bar (several orders, maybe several
  // couriers) rather than one order's own menu.
  async function startAction(action, orderIds, fromBulk = false) {
    // Dispatch Hub: the load sheet is one PDF, courier after courier, and
    // the airway bill asks Courier wise or Product wise. Stores keep
    // PrintByCourierModal below.
    if (fromBulk && user?.isDispatchHub && action === "print_airway_bill") {
      setAirwayBillFilterOrders(orders.filter((o) => orderIds.includes(o.id)));
      return;
    }
    if (fromBulk && user?.isDispatchHub && action === "print_loadsheet") {
      const hasPostEx = orders.some(
        (o) => orderIds.includes(o.id) && (o.courier_name || "").trim().toLowerCase() === "postex"
      );
      // PostEx's load sheet is also their hand-over step - confirmed first.
      if (hasPostEx && !window.confirm("Click to confirm")) {
        return;
      }
      beginLoading("Preparing load sheets");
      try {
        const failed = await ordersService.printByCourier("loadsheet", orderIds);
        if (failed) setError(`Downloaded, but these couriers failed - ${failed}`);
        await reloadAfterChange();
      } catch (err) {
        setError(err.message || "Print failed");
      } finally {
        endLoading();
      }
      return;
    }

    // Bulk loadsheet / airway bill: ask which courier's to download rather
    // than always going to Smartlane.
    if (fromBulk && (action === "print_loadsheet" || action === "print_airway_bill")) {
      setPrintRequest({
        kind: action === "print_loadsheet" ? "loadsheet" : "airway_bill",
        orders: orders.filter((o) => orderIds.includes(o.id)),
      });
      return;
    }

    // Airway bill needs no courier param (Smartlane returns whichever
    // courier actually booked it) - fetch the real document and open it,
    // bypassing the bulk-action endpoint entirely since this returns a
    // document rather than mutating state. print_loadsheet DOES need a
    // courier param (Smartlane's load sheet api is one courier per call),
    // so it falls through to the param-collecting modal below instead.
    if (action === "print_airway_bill") {
      // With more than one order, let the operator split by product (or
      // keep the old "everyone in one PDF" behavior) before anything
      // downloads - see AirwayBillFilterModal.
      if (orderIds.length > 1) {
        setAirwayBillFilterOrders(orders.filter((o) => orderIds.includes(o.id)));
        return;
      }
      beginLoading("Preparing airway bill");
      try {
        await ordersService.printSmartlaneAirwayBill(orderIds);
        reloadAfterChange();
      } catch (err) {
        setError(err.message || "Print failed");
      } finally {
        endLoading();
      }
      return;
    }

    // Same shape as print_airway_bill above - BarqRaftar's labels and our
    // own BarqRaftar load sheet both return a document directly, not a
    // bulk-action mutation.
    if (action === "print_barqraftar_labels" || action === "print_barqraftar_loadsheet") {
      const isLoadSheet = action === "print_barqraftar_loadsheet";
      beginLoading(isLoadSheet ? "Preparing load sheet" : "Preparing labels");
      try {
        await (isLoadSheet
          ? barqraftarService.printLoadSheet(orderIds)
          : barqraftarService.printLabels(orderIds));
        // A load sheet moves its orders on to Awaiting Dispatched; labels
        // tag them Airwaybill Printed (To be packed once both are) - either way the rows change.
        await reloadAfterChange();
      } catch (err) {
        setError(err.message || "Print failed");
      } finally {
        endLoading();
      }
      return;
    }

    // PostEx's airway bills and load sheet are documents too. The load
    // sheet is also PostEx's hand-over step (their Unbooked -> Booked), so
    // it's confirmed first.
    if (action === "print_postex_airway_bill" || action === "print_postex_loadsheet") {
      const isLoadSheet = action === "print_postex_loadsheet";
      const count = `${orderIds.length} order${orderIds.length === 1 ? "" : "s"}`;
      if (
        isLoadSheet &&
        !window.confirm("Click to confirm")
      ) {
        return;
      }
      beginLoading(isLoadSheet ? "Preparing PostEx load sheet" : "Preparing PostEx airway bills");
      try {
        await (isLoadSheet ? postexService.printLoadSheet(orderIds) : postexService.printAirwayBills(orderIds));
        // Load sheet: Awaiting Dispatched. Airway bills: tagged Printed Airwaybill.
        await reloadAfterChange();
      } catch (err) {
        setError(err.message || "Print failed");
      } finally {
        endLoading();
      }
      return;
    }

    // Leopards' airway bills and load sheet - same interception. The load
    // sheet is Leopards' hand-over step too, so it's confirmed first.
    if (action === "print_leopards_airway_bill" || action === "print_leopards_loadsheet") {
      const isLoadSheet = action === "print_leopards_loadsheet";
      const count = `${orderIds.length} order${orderIds.length === 1 ? "" : "s"}`;
      if (
        isLoadSheet &&
        !window.confirm("Click to confirm")
      ) {
        return;
      }
      beginLoading(isLoadSheet ? "Preparing Leopards load sheet" : "Preparing Leopards airway bills");
      try {
        await (isLoadSheet ? leopardsService.printLoadSheet(orderIds) : leopardsService.printAirwayBills(orderIds));
        // Load sheet: Awaiting Dispatched. Airway bills: tagged Printed Airwaybill.
        await reloadAfterChange();
      } catch (err) {
        setError(err.message || "Print failed");
      } finally {
        endLoading();
      }
      return;
    }

    // Everything else opens OrderActionModal first - to collect its params
    // (its FIELD_BY_ACTION), or just to confirm.
    setPendingAction({ action, orderIds });
  }

  function onSubmitPendingAction(params) {
    // Close the popup right away and run in the background - the corner
    // progress pill (LoadingOverlay) shows it's working, and the rest of
    // the page stays usable meanwhile.
    const { action, orderIds } = pendingAction;
    setPendingAction(null);
    // Move to Assigning Courier: run the booking it was asked for - Assign
    // courier (Smartlane / OMS Courier) still asks for its account.
    if (action === MOVE_TO_ASSIGNING) {
      if (params.courier === "assign_courier") setPendingAction({ action: "assign_courier", orderIds });
      // Leopards' Service (Overnight / OverLand) goes along when picked.
      else runAction(params.courier, orderIds, params.service ? { service: params.service } : {});
      return;
    }
    const resume = resumeDetailRef.current;
    resumeDetailRef.current = null;
    Promise.resolve(runAction(action, orderIds, params)).finally(() => {
      // Started from an order's details: back to it, once it's done.
      if (resume) setDetailOrderId(resume.originId);
    });
  }

  async function runAction(action, orderIds, params) {
    const ordersLabel = `${orderIds.length} order${orderIds.length === 1 ? "" : "s"}`;

    // Load sheet returns a document instead of mutating state, so it
    // bypasses the bulk-action endpoint entirely - Smartlane generates it
    // for one courier at a time. We don't actually know which real
    // courier (Leopards, BarqRaftar, ...) Smartlane assigned to a given
    // order - that lives only in Smartlane's own system - so "All" fetches
    // one load sheet per enabled courier instead: each request sends every
    // selected order, and Smartlane's own PDF only includes the ones that
    // actually belong to that courier. Couriers with none of the orders
    // fail quietly - see printSmartlaneLoadSheetForCouriers.
    if (action === "print_loadsheet") {
      const courier = params.courier;
      const couriersToPrint =
        courier === "all"
          ? SMARTLANE_LOAD_SHEET_COURIERS.filter((c) => !c.disabled && c.value !== "all").map((c) => c.value)
          : [courier];
      beginLoading(`Printing load sheet for ${ordersLabel}`);
      try {
        await ordersService.printSmartlaneLoadSheetForCouriers(orderIds, couriersToPrint);
        await reloadAfterChange();
      } catch (err) {
        setError(err.message || "Print failed");
      } finally {
        endLoading();
      }
      return;
    }

    beginLoading(`Updating ${ordersLabel}`);
    setNotice("");
    try {
      // "OMS Courier" / "Smartlane" are synthetic entries in the courier
      // picker (see BOOKING_ACCOUNTS), not real Courier rows - selecting one
      // pushes a booking through that Smartlane account instead of a plain
      // manual courier assignment.
      const bookingAccount =
        action === "assign_courier" && BOOKING_ACCOUNTS.find((a) => a.id === params.courier_id);
      const resolvedAction = bookingAccount ? "push_to_smartlane" : action;
      const resolvedParams = bookingAccount ? { account: bookingAccount.account } : params;

      const data = await ordersService.bulkAction({
        action: resolvedAction,
        orderIds,
        params: resolvedParams,
      });

      // The endpoint reports per-order outcomes with HTTP 200, so a stock
      // rejection arrives here rather than as a thrown error. Surface it as
      // the override prompt instead of a generic failure.
      const blocked = (data?.results || []).filter((r) => r.error_code === "insufficient_stock");
      if (blocked.length > 0) {
        setStockShortfall({
          rows: blocked,
          action: resolvedAction,
          orderIds: blocked.map((r) => r.order_id),
          params: resolvedParams,
        });
        await reloadAfterChange();
        return;
      }

      // Every other per-order rejection (wrong status, Smartlane refused the
      // booking, ...) also comes back with HTTP 200. Without this the modal
      // just closed and the list reloaded unchanged, so a refused action
      // looked exactly like a successful one.
      const failed = (data?.results || []).filter((r) => !r.success);

      // After reloadAfterChange(), which clears the error banner on the way in.
      await reloadAfterChange();
      if (failed.length > 0) setError(describeFailures(failed, orderNumberFor));
      setNotice(describeBatches(data?.batches));
    } catch (err) {
      setError(err.message || "Action failed");
    } finally {
      endLoading();
    }
  }

  async function onProceedDespiteShortage() {
    if (!stockShortfall) return;
    // Same as onSubmitPendingAction: close first, run in the background.
    const { action, orderIds, params } = stockShortfall;
    setStockShortfall(null);
    beginLoading(`Updating ${orderIds.length} order${orderIds.length === 1 ? "" : "s"}`);
    try {
      const data = await ordersService.bulkAction({
        action,
        orderIds,
        params: { ...params, force: true },
      });
      const failed = (data?.results || []).filter((r) => !r.success);
      await reloadAfterChange();
      if (failed.length > 0) setError(describeFailures(failed, orderNumberFor));
      setNotice(describeBatches(data?.batches));
    } catch (err) {
      setError(err.message || "Action failed");
    } finally {
      endLoading();
    }
  }

  // Dispatch Hub stores only: flag the selected orders for FynkTech to
  // dispatch (or take the flag back). Not a status change, so it bypasses
  // the per-status action menus entirely.
  async function sendForDispatch(withdraw = false) {
    const orderIds = Array.from(selectedIds);
    beginLoading(withdraw ? "Withdrawing dispatch request" : "Sending for dispatch");
    try {
      const data = await ordersService.bulkAction({
        action: withdraw ? "withdraw_dispatch_request" : "request_dispatch",
        orderIds,
      });
      const failed = (data?.results || []).filter((r) => !r.success);
      await reloadAfterChange();
      if (failed.length > 0) setError(describeFailures(failed, orderNumberFor));
    } catch (err) {
      setError(err.message || "Action failed");
    } finally {
      endLoading();
    }
  }

  function onSubmitSearch(e) {
    e.preventDefault();
    setAppliedSearch(search);
  }

  // The orders the open action popup is for - ticked rows, or the one
  // order whose details it was opened from.
  const pendingOrders = (pendingAction?.orderIds || [])
    .map((id) => seenOrders.current.get(id) || orders.find((o) => o.id === id))
    .filter(Boolean);

  // The confirm popup's title: the card the orders are moving from.
  const pendingFromCard = (() => {
    const cards = new Set(pendingOrders.map((o) => o.workflow_card));
    if (cards.size === 1) return cardTab([...cards][0])?.label;
    return activeStatus?.startsWith("card:") ? STATUS_TABS.find((t) => t.value === activeStatus)?.label : undefined;
  })();

  return (
    <div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="flex items-center gap-2">
            {fromDashboard ? (
              <button
                type="button"
                // Back keeps the dashboard's range; a link opened on its own
                // has nothing to go back to.
                onClick={() => (window.history.length > 1 ? router.back() : router.push("/dashboard"))}
                aria-label="Back to dashboard"
                title="Back to dashboard"
                className="-ml-1 rounded-md p-1 text-slate-500 hover:bg-surface hover:text-slate-900"
              >
                <svg className="h-6 w-6" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M15 19l-7-7 7-7" />
                </svg>
              </button>
            ) : null}
            <h1 className="text-2xl font-semibold text-slate-900">
              {user?.isAllOrders ? "All Orders" : user?.isDispatchHub ? "Dispatch Hub Orders" : "Local Orders"}
              {dashboardGroup ? <span className="text-slate-400"> · {dashboardGroup}</span> : null}
            </h1>
            <span className="text-sm text-slate-500">
              {counts == null ? "Loading…" : `${(counts.all ?? 0).toLocaleString()} orders`}
            </span>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <DateRangeFilter
            dateFrom={appliedFilters.date_from}
            dateTo={appliedFilters.date_to}
            onApplyDateRange={(date_from, date_to) => {
              setSessionRange(date_from, date_to);
              setFilters((f) => ({ ...f, date_from, date_to }));
              setAppliedFilters((f) => ({ ...f, date_from, date_to }));
            }}
            onClearDateRange={() => {
              setSessionRange("", "");
              setFilters((f) => ({ ...f, date_from: "", date_to: "" }));
              setAppliedFilters((f) => ({ ...f, date_from: "", date_to: "" }));
            }}
          />
          {canEditOrders ? (
            <Button variant="secondary" onClick={() => setNewOrderOpen(true)}>
              Manual Order
            </Button>
          ) : null}
          <CsvExportButton filterParams={queryParams} selectedIds={Array.from(selectedIds)} />
          {!canEditOrders ? null : user?.isDispatchHub ? (
            <Button variant="secondary" onClick={() => setImportOpen(true)}>
              Import
            </Button>
          ) : user?.is_manual_store ? (
            <Button variant="secondary" onClick={() => setImportOrdersOpen(true)}>
              Import orders
            </Button>
          ) : (
            <Button variant="secondary" onClick={() => setImportOpen(true)}>
              Import
            </Button>
          )}
          {showShopifyPush && (shopifyPending?.connected || shopifyPending?.count > 0) ? (
            <Button
              variant="secondary"
              onClick={() => setShopifyPushOpen(true)}
              disabled={!shopifyPending?.count}
              title={
                shopifyPending?.count
                  ? `${shopifyPending.count} ${
                      shopifyPending.count === 1 ? "order has" : "orders have"
                    } edits or cancels not yet on Shopify`
                  : "Every edit and cancel made here is on Shopify"
              }
            >
              Push to Shopify
              {shopifyPending?.count > 0 ? (
                <span className="ml-1.5 rounded-full bg-brand-800 px-1.5 text-[11px] font-semibold leading-5 text-white">
                  {shopifyPending.count}
                </span>
              ) : null}
            </Button>
          ) : null}
        </div>
      </div>

      {error ? (
        // Small, only as wide as its words (user, 2026-12-11) - not a
        // full-width red bar.
        <div className="mt-3 flex">
          <p
            role="alert"
            className="inline-flex max-w-full items-start gap-2 rounded-md border border-red-200 bg-red-50 px-2.5 py-1 text-xs font-medium text-red-700"
          >
            <span className="min-w-0 break-words">{error}</span>
            <button
              type="button"
              onClick={() => setError("")}
              className="shrink-0 text-red-400 hover:text-red-700"
              aria-label="Dismiss"
            >
              ✕
            </button>
          </p>
        </div>
      ) : null}
      {notice ? (
        <p className="mt-4 flex items-center justify-between gap-3 rounded-md bg-green-50 px-3 py-2 text-sm text-green-700">
          <span>{notice}</span>
          <button type="button" onClick={() => setNotice("")} className="text-green-700/70 hover:text-green-900" aria-label="Dismiss">
            ✕
          </button>
        </p>
      ) : null}

      <div className="mt-3">
        <OrderStatusTabs counts={counts} activeStatus={activeStatus} onChange={setActiveStatus} />

        <OrdersToolbar
          search={search}
          onSearchChange={(value) => {
            setSearch(value);
            // Emptying the box brings every order back without another click.
            if (!value.trim() && appliedSearch) setAppliedSearch("");
          }}
          onSubmitSearch={onSubmitSearch}
          onAutoSearch={(value) => setAppliedSearch(value)}
          rowSuggestions={orders.flatMap((o) => [o.order_number, o.customer_name, o.tracking_number])}
          selectedCount={selectedIds.size}
          availableActions={availableActions}
          noActionsReason={noActionsReason}
          tabHasActions={tabHasActions}
          onRaiseTicket={viewOnly ? undefined : () => setTicketOrder(selectedOrders[0])}
          onAction={(action) => startAction(action, Array.from(selectedIds), true)}
          onRefresh={() => {
            // A real page reload, like the browser's - the cached view is
            // dropped first so the reload can't paint stale rows from it.
            invalidateViewCache();
            window.location.reload();
          }}
          refreshing={loading}
          filtersButton={(() => {
            const active = activeFilterCount(appliedFilters, { hub: Boolean(user?.isDispatchHub) });
            return (
              <button
                type="button"
                onClick={() => setFiltersOpen((o) => !o)}
                className={`inline-flex items-center gap-1.5 rounded-md border px-4 py-2 text-sm font-medium ${
                  active || filtersOpen
                    ? "border-brand-300 bg-brand-50 text-brand-800"
                    : "border-surface-border bg-white text-slate-800 hover:bg-slate-50"
                }`}
              >
                <svg className="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M3 4h18l-7 8v6l-4 2v-8L3 4z" />
                </svg>
                Filters{active ? ` (${active})` : ""}
              </button>
            );
          })()}
        />

        {filtersOpen ? (
          <OrderFieldFilters
            applied={appliedFilters}
            baseParams={queryParams}
            hub={user?.isDispatchHub ? { stores: hubStoreOptions || [] } : null}
            onApply={(next) => {
              setFilters((f) => ({ ...f, ...next }));
              setAppliedFilters((f) => ({ ...f, ...next }));
              setPage(1);
            }}
            onClose={() => setFiltersOpen(false)}
          />
        ) : null}

        {activeStatus === ASSIGNING_COURIER_TAB ? (
          <div className="mb-3 flex items-center justify-between gap-3 rounded-md border border-surface-border bg-white px-4 py-2">
            <span className="text-sm text-slate-600">
              Scan each parcel&apos;s barcode to mark it Packed - only orders with a tracking number (To be printed / printed / To be packed).
            </span>
            <Button onClick={() => setScanOpen(true)}>Scan</Button>
          </div>
        ) : null}

        {showFixCities ? (
          <div className="mb-3 flex flex-wrap items-center justify-between gap-3 rounded-md border border-surface-border bg-white px-4 py-2">
            <span className="text-sm text-slate-600">
              City spelling mistakes? Fix Cities corrects them from the address -{" "}
              {selectedIds.size ? `the ${selectedIds.size} selected order${selectedIds.size === 1 ? "" : "s"}` : "every order in this card"}.
              Sure ones are fixed, the rest wait for you to check.
            </span>
            <div className="flex flex-wrap items-center gap-2">
              {cityFixCounts?.need_check ? (
                <Button
                  variant="secondary"
                  onClick={() => setFixCitiesRequest({ mode: "review", filters: queryParams })}
                  className="!border-amber-300 !bg-amber-50 !text-amber-800 hover:!bg-amber-100"
                >
                  {cityFixCounts.need_check} need checking
                </Button>
              ) : cityFixCounts?.fixed ? (
                <Button variant="secondary" onClick={() => setFixCitiesRequest({ mode: "review", filters: queryParams })}>
                  {cityFixCounts.fixed} fixed
                </Button>
              ) : null}
              <Button
                onClick={() =>
                  setFixCitiesRequest({ mode: "run", orderIds: Array.from(selectedIds), filters: queryParams })
                }
              >
                Fix Cities{selectedIds.size ? ` (${selectedIds.size})` : ""}
              </Button>
            </div>
          </div>
        ) : null}

        {selectedIds.size > 0 ? (
          <div className="mb-3 flex items-center justify-between rounded-md border border-brand-200 bg-brand-50 px-4 py-2">
            <span className="text-sm font-medium text-brand-900">
              {selectedIds.size} order{selectedIds.size === 1 ? "" : "s"} selected
            </span>
            <div className="flex flex-wrap gap-2">
              {inDispatchHub && !user?.isDispatchHub ? (
                selectedOrders.some((o) => o.dispatch_requested_at) ? (
                  <Button variant="secondary" onClick={() => sendForDispatch(true)}>
                    Withdraw dispatch request
                  </Button>
                ) : (
                  <Button onClick={() => sendForDispatch(false)}>Send for dispatch</Button>
                )
              ) : null}
              {/* Every action is in the toolbar's Actions menu. */}
            </div>
          </div>
        ) : null}

        <OrdersTable
          orders={sortedOrders}
          loading={loading}
          selectedIds={selectedIds}
          onToggleSelect={onToggleSelect}
          onToggleSelectAll={onToggleSelectAll}
          onOpenDetail={setDetailOrderId}
          showStoreColumn={Boolean(user?.isDispatchHub)}
          showProductColumn={!user?.isDispatchHub}
          showTransitColumn={activeStatus === CRITICAL_TAB}
          showSubStatusColumn={SUB_STATUS_TABS.has(activeStatus)}
          showShipperAdviceColumn={activeStatus === "card:undelivered" || activeStatus === "card:return_in_transit"}
          showReceivingColumn={activeStatus === "card:return_in_transit" || activeStatus === "card:returned"}
          onRecreate={
            canEditOrders
              ? (order) => {
                  setRecreateFrom(order);
                  setNewOrderOpen(true);
                }
              : undefined
          }
          onOpenCustomer={showCustomerRatio ? setCustomerPhone : undefined}
        />
        {customerPhone ? (
          <CustomerProfileModal phone={customerPhone} onClose={() => setCustomerPhone(null)} />
        ) : null}

        <Pagination
          page={page}
          pageSize={pageSize}
          count={orderCount}
          maxPageSize={500}
          onPageChange={setPage}
          onPageSizeChange={(size) => {
            setPageSize(size);
            setPage(1);
          }}
        />
      </div>

      <NewOrderModal
        open={newOrderOpen}
        recreateFrom={recreateFrom}
        stores={user?.isDispatchHub ? hubStoreOptions || [] : null}
        onClose={() => {
          setNewOrderOpen(false);
          setRecreateFrom(null);
        }}
        onCreated={reloadAfterChange}
      />
      <ImportOrdersModal
        stores={user?.isDispatchHub ? hubStoreOptions || [] : null}
        open={importOpen}
        onClose={() => setImportOpen(false)}
        onImported={reloadAfterChange}
      />
      <ImportNewOrdersModal
        open={importOrdersOpen}
        onClose={() => setImportOrdersOpen(false)}
        onImported={reloadAfterChange}
      />
      <OrderActionModal
        action={pendingAction?.action}
        count={pendingAction?.orderIds?.length || 0}
        fromCard={pendingFromCard}
        currentCourier={[...new Set(pendingOrders.map((o) => o.courier_name).filter(Boolean))].join(", ")}
        currentTag={[...new Set(pendingOrders.map((o) => latestTag(o)?.text).filter(Boolean))].join(", ")}
        courierReason={[...new Set(pendingOrders.map((o) => o.courier_reason).filter(Boolean))].join(", ")}
        adviceOrders={pendingOrders}
        couriers={
          pendingAction?.action === "assign_courier" && bookingAccounts.length
            ? // Only the synthetic booking-account entries actually book
              // anything right now (see bookingAccount/resolvedAction above) -
              // real courier rows (Trax, TCS, Leopards, ...), minus the
              // "Smartlane"/"OMS Courier" rows those bookings create as
              // plain Courier FKs, are shown greyed out as coming soon
              // instead of offered as a working manual-assign path.
              [
                ...bookingAccounts.map(({ id, name }) => ({ id, name })),
                ...couriers
                  .filter((c) => !isBookingAccountCourier(c))
                  .map((c) => ({ ...c, name: `${c.name} (Coming Soon)`, disabled: true })),
              ]
            : couriers
        }
        options={
          pendingAction?.action === "change_courier"
            ? changeCourierOptions
            : pendingAction?.action === MOVE_TO_ASSIGNING
              ? availableActions.find((a) => a.action === MOVE_TO_ASSIGNING)?.choices
              : undefined
        }
        onClose={() => {
          setPendingAction(null);
          // Popup cancelled: back to the order it came from.
          const resume = resumeDetailRef.current;
          resumeDetailRef.current = null;
          if (resume) setDetailOrderId(resume.originId);
        }}
        onSubmit={onSubmitPendingAction}
      />
      <StockShortageModal
        shortfalls={stockShortfall?.rows}
        onProceed={onProceedDespiteShortage}
        onClose={() => setStockShortfall(null)}
      />
      <PrintByCourierModal
        request={printRequest}
        accounts={printAccounts}
        onClose={() => setPrintRequest(null)}
        onPrinted={(kind) => {
          // Loadsheet advances status; airway bill stamps Printed Airwaybill.
          if (kind === "loadsheet" || kind === "airway_bill") reloadAfterChange();
        }}
      />
      <AirwayBillFilterModal
        orders={airwayBillFilterOrders}
        byCourier={Boolean(user?.isDispatchHub)}
        onClose={() => setAirwayBillFilterOrders(null)}
        onGenerated={() => reloadAfterChange()}
      />
      <OrderDetailPanel
        orderId={detailOrderId}
        initialOrder={detailRow}
        onPrev={orderNav.onPrev}
        onNext={orderNav.onNext}
        position={orderNav.position}
        couriers={couriers}
        bookingAccounts={bookingAccounts}
        startEditing={detailStartEditing}
        readOnly={viewOnly}
        onRaiseTicket={setTicketOrder}
        // Assigning Courier's five, run exactly as from the selection bar.
        onAssigningAction={(action, order) => {
          if (ASSIGNING_COURIER_ACTIONS.some((a) => a.action === action)) {
            resumeDetailRef.current = { originId: order.id };
          }
          setDetailOrderId(null);
          setDetailStartEditing(false);
          startAction(action, [order.id], true);
        }}
        onClose={() => {
          setDetailOrderId(null);
          setDetailStartEditing(false);
        }}
        onOrderChanged={reloadAfterChange}
      />
      <ScanPackModal open={scanOpen} onClose={() => setScanOpen(false)} onPacked={reloadAfterChange} />
      <OrderShopifyPushModal
        open={shopifyPushOpen}
        onClose={() => {
          setShopifyPushOpen(false);
          loadShopifyPending();
        }}
        onPushed={loadShopifyPending}
      />
      <FixCitiesModal
        request={fixCitiesRequest}
        onClose={() => {
          setFixCitiesRequest(null);
          setCityFixTick((t) => t + 1);
        }}
        onChanged={() => {
          setSelectedIds(new Set());
          reloadAfterChange();
        }}
        onShowInList={(values) => {
          const f_city_fix = JSON.stringify(values);
          setFilters((f) => ({ ...f, f_city_fix }));
          setAppliedFilters((f) => ({ ...f, f_city_fix }));
          setPage(1);
        }}
      />
      <CreateTicketDialog
        open={Boolean(ticketOrder)}
        order={ticketOrder}
        onClose={() => setTicketOrder(null)}
        onCreated={() => setTicketOrder(null)}
      />
    </div>
  );
}
