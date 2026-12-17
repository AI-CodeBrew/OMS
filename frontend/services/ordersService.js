import apiConfig from "../config/apiConfig";
import { API_ENDPOINTS } from "../constants/apiEndpoints";
import authService from "./authService";
import { getAirwayBillsPerPage } from "../lib/airwayBillLayout";

function buildQuery(params = {}) {
  const search = new URLSearchParams();
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== "") search.set(key, value);
  });
  const qs = search.toString();
  return qs ? `?${qs}` : "";
}

class OrdersService {
  // Returns DRF's paginated shape: {count, next, previous, results}.
  async list(params = {}) {
    const response = await fetch(
      `${apiConfig.baseUrl}${API_ENDPOINTS.oms.orders}${buildQuery(params)}`,
      { headers: authService.getAuthHeaders() }
    );
    const data = await response.json().catch(() => ({ count: 0, results: [] }));
    if (!response.ok) {
      throw new Error(data.detail || "Failed to load orders");
    }
    return data;
  }

  // Suggestions for the search bar's product-name autocomplete - a plain
  // {results: [...]} list, not paginated.
  async suggestProductNames(q) {
    if (!q || !q.trim()) return [];
    const response = await fetch(
      `${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderProductNames}${buildQuery({ q })}`,
      { headers: authService.getAuthHeaders() }
    );
    const data = await response.json().catch(() => ({ results: [] }));
    if (!response.ok) return [];
    return data.results || [];
  }

  // Dispatch Hub's Products picker: the distinct products in the given
  // stores' orders ({store, status, q}) -
  // {results: [{product_name, order_count}], truncated}.
  async storeProducts(params) {
    const response = await fetch(
      `${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderStoreProducts}${buildQuery(params)}`,
      { headers: authService.getAuthHeaders() }
    );
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to load products");
    return data;
  }

  // The Manual Order form's Store picker: [{store_id, store_name,
  // organization_id, organization_name, organization_code}].
  async storeOptions() {
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderStoreOptions}`, {
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to load stores");
    return data.results || [];
  }

  // The Manual Order form's product name <-> SKU fill: [{product_name, sku}]
  // matching q (organization_id needed in the Dispatch Hub).
  async productLookup(params) {
    const response = await fetch(
      `${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderProductLookup}${buildQuery(params)}`,
      { headers: authService.getAuthHeaders() }
    );
    const data = await response.json().catch(() => ({}));
    if (!response.ok) return [];
    return data.results || [];
  }

  // One list filter's choices (field: f_shop / f_city / f_province /
  // f_courier) for the orders the page shows: {results: [{value, label,
  // count}], truncated}.
  async filterOptions(params) {
    const response = await fetch(
      `${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderFilterOptions}${buildQuery(params)}`,
      { headers: authService.getAuthHeaders() }
    );
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to load filter options");
    return data;
  }

  // The Critical Orders page's cards: {reasons: [{key, label, description,
  // count}]}. A reason's orders come from list({critical_reason: key}).
  async criticalSummary(params = {}) {
    const response = await fetch(
      `${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderCriticalSummary}${buildQuery(params)}`,
      { headers: authService.getAuthHeaders() }
    );
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to load critical orders");
    return data;
  }

  // Critical Orders > Shipper Advice Needed's Auto Reattempt switch
  // (backend: oms.auto_advice): {scope: "store" | "hub" | null, enabled,
  // hub_on, mode: "dry_run" | "live", interval_minutes, remarks,
  // today: {sent, would_send, refused}, log: [...]}.
  async autoAdvice() {
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderAutoAdvice}`, {
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to load Auto Reattempt");
    return data;
  }

  async setAutoAdvice(enabled) {
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderAutoAdvice}`, {
      method: "POST",
      headers: { ...authService.getAuthHeaders(), "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: Boolean(enabled) }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to change Auto Reattempt");
    return data;
  }

  async dashboard(params = {}) {
    const response = await fetch(
      `${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderDashboard}${buildQuery(params)}`,
      { headers: authService.getAuthHeaders() }
    );
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.detail || "Failed to load dashboard");
    }
    return data;
  }

  async returnsSummary(params = {}) {
    const response = await fetch(
      `${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderReturnsSummary}${buildQuery(params)}`,
      { headers: authService.getAuthHeaders() }
    );
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.detail || "Failed to load returns summary");
    }
    return data;
  }

  async downloadReturnsCsv({ dateFrom, dateTo } = {}) {
    const response = await fetch(
      `${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderReturnsSummary}${buildQuery({
        date_from: dateFrom,
        date_to: dateTo,
        export: "csv",
      })}`,
      { headers: authService.getAuthHeaders() }
    );
    if (!response.ok) throw new Error("Report export failed");
    const blob = await response.blob();
    const url = window.URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `returns_report_${dateFrom || "all"}_to_${dateTo || "all"}.csv`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.URL.revokeObjectURL(url);
  }

  async warmup({ pageSize, dashKeys = [] } = {}) {
    const search = new URLSearchParams();
    if (pageSize) search.set("page_size", String(pageSize));
    dashKeys.forEach((key) => {
      if (key != null && key !== "") search.append("dash", key);
    });
    const qs = search.toString();
    const response = await fetch(
      `${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderWarmup}${qs ? `?${qs}` : ""}`,
      { headers: authService.getAuthHeaders() }
    );
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.detail || "Failed to load order views");
    }
    return data;
  }

  // A Dashboard card's orders split into its OMS types:
  // {group, types: [{key, label, count}], total}.
  async dashboardBreakdown(params = {}) {
    const response = await fetch(
      `${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderDashboardBreakdown}${buildQuery(params)}`,
      { headers: authService.getAuthHeaders() }
    );
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.detail || "Failed to load the breakdown");
    }
    return data;
  }

  async counts(params = {}) {
    const response = await fetch(
      `${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderCounts}${buildQuery(params)}`,
      { headers: authService.getAuthHeaders() }
    );
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.detail || "Failed to load order counts");
    }
    return data;
  }

  // Whether the store can also create a manual order on Shopify, and the
  // order number it gets otherwise (the one after the newest order).
  // organizationId: the Dispatch Hub's picked store (the Hub has no store
  // of its own).
  async getNewOrderInfo(organizationId = "") {
    const query = organizationId ? `?organization_id=${encodeURIComponent(organizationId)}` : "";
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.orders}new-order-info/${query}`, {
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.detail || "Failed to load order details");
    }
    return data;
  }

  // The couriers' city list - only these spellings pass Approve.
  async getCityNames() {
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.cities}`, {
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.detail || "Failed to load cities");
    }
    return data.cities || [];
  }

  // Fix Cities (Awaiting Confirmation): the ticked orders, or - with none
  // ticked - every order the card shows under `filters`. Sure fixes are made;
  // answers {summary, fixed, check}.
  async fixCities({ orderIds = [], filters = {} } = {}) {
    return this._postJson(API_ENDPOINTS.oms.orderFixCities, { order_ids: orderIds, filters }, "Fix Cities failed");
  }

  // The popup reopened: {check, fixed}; countOnly - {need_check, fixed}.
  async fixCitiesReview(filters = {}, { countOnly = false } = {}) {
    const params = { ...filters, status: undefined, page: undefined, page_size: undefined };
    if (countOnly) params.count_only = "1";
    const response = await fetch(
      `${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderFixCitiesReview}${buildQuery(params)}`,
      { headers: authService.getAuthHeaders() }
    );
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to load the city checks");
    return data;
  }

  // Push to Shopify: the list of OMS edits / cancels not on Shopify yet -
  // {live, live_error, connected, total, orders: [{id, order_number, error,
  // lines: [{key, label, oms, shopify, rev}]}]}; countOnly - {count, connected}.
  async shopifyPending({ countOnly = false } = {}) {
    const response = await fetch(
      `${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderShopifyPending}${countOnly ? "?count_only=1" : ""}`,
      { headers: authService.getAuthHeaders() }
    );
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to load the changes waiting for Shopify");
    return data;
  }

  // The ticked lines: [{id, lines: {key: rev}}], at most 5 orders a call.
  // Answers {results: [{id, order_number, success, pushed, errors}]}.
  async pushToShopify(changes) {
    return this._postJson(API_ENDPOINTS.oms.orderShopifyPush, { changes }, "Push to Shopify failed");
  }

  // fixes: [{order_id, city}] - a person's picks. Answers {results}.
  async fixCity(fixes) {
    return this._postJson(API_ENDPOINTS.oms.orderFixCity, { fixes }, "Could not fix the city");
  }

  // Puts the city back as it was before the fix. Answers {order}.
  async undoCityFix(orderId) {
    return this._postJson(API_ENDPOINTS.oms.orderUndoCityFix, { order_id: orderId }, "Could not undo");
  }

  async _postJson(path, body, fallback) {
    const response = await fetch(`${apiConfig.baseUrl}${path}`, {
      method: "POST",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify(body),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || `${fallback} (HTTP ${response.status})`);
    return data;
  }

  // The tags this store's orders already carry - Update Tag's dropdown.
  async getOrderTags() {
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderTags}`, {
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.detail || "Failed to load tags");
    }
    return data.results || [];
  }

  async create(order) {
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.orders}`, {
      method: "POST",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify(order),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const message =
        data.detail || (typeof data === "object" ? JSON.stringify(data) : "Failed to create order");
      throw new Error(message);
    }
    return data;
  }

  async bulkAction({ action, orderIds, params = {} }) {
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderBulkAction}`, {
      method: "POST",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify({ action, order_ids: orderIds, params }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      // A 500 renders as HTML, so `data` is empty and there's no `detail` to
      // show - fall back to the status code rather than a bare "Bulk action
      // failed" that tells the user nothing about what went wrong.
      throw new Error(data.detail || `Bulk action failed (HTTP ${response.status})`);
    }
    return data;
  }

  async isInDispatchHub() {
    const response = await fetch(
      `${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderDispatchHubMembership}`,
      { headers: authService.getAuthHeaders() }
    );
    const data = await response.json().catch(() => ({}));
    return response.ok && Boolean(data.in_dispatch_hub);
  }

  async scanDispatch({ orderNumber, trackingNumber = "" }) {
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderScanDispatch}`, {
      method: "POST",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify({ order_number: orderNumber, tracking_number: trackingNumber }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.detail || "Scan failed");
    }
    return data;
  }

  // Assigning Courier's Scan: a parcel's barcode (tracking or order number)
  // marks it Packed. Returns { success, reason, order_number } either way.
  async scanPack({ code }) {
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderScanPack}`, {
      method: "POST",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify({ code }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.detail || "Scan failed");
    }
    return data;
  }

  async scanReturn({ orderNumber, reason = "" }) {
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderScanReturn}`, {
      method: "POST",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify({ order_number: orderNumber, reason }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.detail || "Scan failed");
    }
    return data;
  }

  async _postForDocument(url, body) {
    const response = await fetch(url, {
      method: "POST",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify(body),
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.detail || "Failed to generate document");
    }
    return response.blob();
  }

  async _postAndDownloadDocument(url, body, filename) {
    this._saveBlob(await this._postForDocument(url, body), filename);
  }

  _saveBlob(blob, filename) {
    const blobUrl = window.URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = blobUrl;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.URL.revokeObjectURL(blobUrl);
  }

  // Real Smartlane-generated documents (proxied from Smartlane's own api,
  // rendered to actual PDF server-side) - always match whichever courier
  // Smartlane actually booked.
  // `label` is purely a filename hint (e.g. a product name) for callers
  // generating several airway bills back to back - Smartlane's response
  // carries no such distinction, so without it every download would land
  // as the same "airway-bill-<date>.pdf" name.
  async printSmartlaneAirwayBill(orderIds, label) {
    const dateStamp = new Date().toISOString().slice(0, 10);
    const suffix = label
      ? `-${label.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40)}`
      : "";
    await this._postAndDownloadDocument(
      `${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderSmartlaneAirwayBill}`,
      { order_ids: orderIds },
      `airway-bill${suffix}-${dateStamp}.pdf`
    );
  }

  // Dispatch Hub: one PDF, courier after courier, whichever courier booked
  // each order. kind: "loadsheet" | "airway_bill". `label` is a filename
  // hint. Returns which couriers failed ("" when none did) - the rest still
  // downloaded. Airway bills: PostEx's and Leopards' come as many to a
  // sheet as this browser's choice (lib/airwayBillLayout.js).
  async printByCourier(kind, orderIds, label = "by-courier") {
    const body = { kind, order_ids: orderIds };
    if (kind === "airway_bill") body.per_page = getAirwayBillsPerPage();
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderPrintByCourier}`, {
      method: "POST",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify(body),
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.detail || "Failed to generate document");
    }
    const dateStamp = new Date().toISOString().slice(0, 10);
    const suffix = label.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40);
    const name = kind === "loadsheet" ? "loadsheet" : "airway-bill";
    this._saveBlob(await response.blob(), `${name}-${suffix}-${dateStamp}.pdf`);
    return response.headers.get("X-Print-Failed") || "";
  }

  async printSmartlaneLoadSheet(orderIds, courier) {
    const dateStamp = new Date().toISOString().slice(0, 10);
    await this._postAndDownloadDocument(
      `${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderSmartlaneLoadSheet}`,
      { order_ids: orderIds, courier },
      `loadsheet-${courier}-${dateStamp}.pdf`
    );
  }

  // "All" in the courier picker: Smartlane builds a load sheet for one
  // courier at a time and we don't know which courier it booked each order
  // with, so ask for every courier and keep whichever come back. A courier
  // that has none of these orders is rejected by Smartlane - expected here,
  // so it's only an error when no courier produced a load sheet at all.
  async printSmartlaneLoadSheetForCouriers(orderIds, couriers) {
    let printed = 0;
    let firstError = null;
    for (const courier of couriers) {
      try {
        await this.printSmartlaneLoadSheet(orderIds, courier);
        printed += 1;
      } catch (err) {
        firstError = firstError || err;
      }
    }
    if (printed === 0 && firstError) throw firstError;
  }

  async exportCsv(params = {}) {
    const response = await fetch(
      `${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderExport}${buildQuery(params)}`,
      { headers: authService.getAuthHeaders() }
    );
    if (!response.ok) {
      throw new Error("Export failed");
    }
    return response.blob();
  }

  // Uploads a courier/settlement sheet. Defaults to a preview: nothing is
  // written unless apply is true, so the UI can show the diff first.
  // `courier` (barqraftar / postex / smartlane) marks the sheet as that
  // courier's own portal export; without it it's the aggregator's sheet.
  async importCsv(file, { apply = false, overwriteFinal = false, store = "", courier = "" } = {}) {
    const form = new FormData();
    form.append("file", file);
    // Dispatch Hub only: which of its stores the sheet is for.
    if (store) form.append("store", store);
    if (courier) form.append("courier", courier);
    form.append("apply", apply ? "true" : "false");
    form.append("overwrite_final", overwriteFinal ? "true" : "false");

    // Content-Type is dropped on purpose - the browser has to set it so the
    // multipart boundary is included.
    const headers = { ...authService.getAuthHeaders() };
    delete headers["Content-Type"];

    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderImport}`, {
      method: "POST",
      headers,
      body: form,
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.detail || "Import failed");
    }
    return data;
  }

  // Creates orders from a manual store's spreadsheet (unlike importCsv
  // above, which only ever updates orders that already exist). Same
  // preview-first convention: pass apply=true to actually write.
  // onShopify: also create each order on the store's Shopify (Shopify numbers
  // it) - a few orders per call from `start`; call again with the reply's
  // `next` until it's null.
  async importOrders(file, { apply = false, onShopify = false, start = 0 } = {}) {
    const form = new FormData();
    form.append("file", file);
    form.append("apply", apply ? "true" : "false");
    if (onShopify) {
      form.append("on_shopify", "true");
      form.append("start", String(start || 0));
    }

    const headers = { ...authService.getAuthHeaders() };
    delete headers["Content-Type"];

    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderImportOrders}`, {
      method: "POST",
      headers,
      body: form,
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.detail || "Import failed");
    }
    return data;
  }

  // Triggers a browser download of the blank CSV template for importOrders.
  async downloadImportTemplate() {
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderImportTemplate}`, {
      headers: authService.getAuthHeaders(),
    });
    if (!response.ok) throw new Error("Could not download the template");
    const blob = await response.blob();
    const url = window.URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "order_import_template.csv";
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.URL.revokeObjectURL(url);
  }

  async get(id) {
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.order(id)}`, {
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.detail || "Failed to load order");
    }
    return data;
  }

  async update(id, patch) {
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.order(id)}`, {
      method: "PATCH",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify(patch),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const message =
        data.detail || (typeof data === "object" ? JSON.stringify(data) : "Failed to save order");
      throw new Error(message);
    }
    return data;
  }

  async listNotes(orderId, kind) {
    const response = await fetch(
      `${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderNotes(orderId)}${buildQuery({ kind })}`,
      { headers: authService.getAuthHeaders() }
    );
    const data = await response.json().catch(() => ([]));
    if (!response.ok) throw new Error(data.detail || "Failed to load notes");
    return data;
  }

  async createNote(orderId, { kind, body }) {
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderNotes(orderId)}`, {
      method: "POST",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify({ kind, body }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to add note");
    return data;
  }

  async listTransactions(orderId) {
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderTransactions(orderId)}`, {
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ([]));
    if (!response.ok) throw new Error(data.detail || "Failed to load transactions");
    return data;
  }

  async createTransaction(orderId, transaction) {
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderTransactions(orderId)}`, {
      method: "POST",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify(transaction),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to add transaction");
    return data;
  }

  async listLog(orderId) {
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderLog(orderId)}`, {
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ([]));
    if (!response.ok) throw new Error(data.detail || "Failed to load order log");
    return data;
  }

  // { smartlane: everything Smartlane reported (or null), dispatch_hub }
  async getTracking(orderId) {
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderTracking(orderId)}`, {
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to load tracking");
    return data;
  }

  async listCustomerHistory(orderId) {
    const response = await fetch(
      `${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderCustomerHistory(orderId)}`,
      { headers: authService.getAuthHeaders() }
    );
    const data = await response.json().catch(() => ([]));
    if (!response.ok) throw new Error(data.detail || "Failed to load customer history");
    return data;
  }

  async listSplitOrders(orderId) {
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderSplitOrders(orderId)}`, {
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ([]));
    if (!response.ok) throw new Error(data.detail || "Failed to load split orders");
    return data;
  }

  async createSplit(orderId, items) {
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.orderSplit(orderId)}`, {
      method: "POST",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify({ items }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to split order");
    return data;
  }
}

export const ordersService = new OrdersService();
export default ordersService;
