import apiConfig from "../config/apiConfig";
import { API_ENDPOINTS } from "../constants/apiEndpoints";
import authService from "./authService";

function buildQuery(params = {}) {
  const search = new URLSearchParams();
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== "") search.set(key, value);
  });
  const qs = search.toString();
  return qs ? `?${qs}` : "";
}

// DRF's field errors ({"name": ["This field is required."]}) as one line,
// for responses without a `detail`.
function fieldErrors(data) {
  return Object.entries(data || {})
    .map(([field, errors]) => `${field}: ${Array.isArray(errors) ? errors.join(" ") : errors}`)
    .join("; ");
}

async function request(url, options = {}) {
  const response = await fetch(url, { headers: authService.getAuthHeaders(), ...options });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.detail || fieldErrors(data) || "Request failed");
  }
  return data;
}

class WmsService {
  // A pair of tokens linking this Scan panel to a phone (ScanPanel's QR code).
  async createScanSession() {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.scanSessions}`, { method: "POST" });
  }

  // Ends this laptop's phone-scanning session (its own token) - its phone
  // stops at once (backend core/scan_sessions.end_host_session).
  async endScanSession(token) {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.scanSessionsEnd}`, {
      method: "POST",
      body: JSON.stringify({ token }),
    });
  }

  // --- Warehouses ---
  async listWarehouses() {
    const data = await request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.warehouses}`);
    return data.results || data;
  }

  async createWarehouse({ code, name, is_default = false }) {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.warehouses}`, {
      method: "POST",
      body: JSON.stringify({ code, name, is_default, is_active: true }),
    });
  }

  // Add Warehouse on the Purchase Orders page - its code is made from the name.
  async addWarehouse({ name, city, address, poc_name, poc_phone, remark }) {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.warehouses}`, {
      method: "POST",
      body: JSON.stringify({ name, city, address, poc_name, poc_phone, remark, is_active: true }),
    });
  }

  // The Warehouses page (IMS): each warehouse with its stock and PO totals.
  async warehousesSummary() {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.warehousesSummary}`);
  }

  // Edit a warehouse's details (Warehouses page). Its code, default and
  // active flags are left as they are.
  async updateWarehouse(id, { name, city, address, poc_name, poc_phone, remark }) {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.warehouse(id)}`, {
      method: "PATCH",
      body: JSON.stringify({ name, city, address, poc_name, poc_phone, remark }),
    });
  }

  // --- Suppliers / Purchase orders ---
  async listSuppliers() {
    const data = await request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.suppliers}`);
    return data.results || data;
  }

  async addSupplier({ name, phone, city }) {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.suppliers}`, {
      method: "POST",
      body: JSON.stringify({ name, phone, city }),
    });
  }

  // {count, results} - params: state (received | partial | not_received), search, page, page_size.
  async listPurchaseOrders(params = {}) {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.purchaseOrders}${buildQuery(params)}`);
  }

  async purchaseOrderSummary() {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.purchaseOrderSummary}`);
  }

  // { supplier, warehouse, ordered_at, lines: [{sku, product_name, image_url,
  // quantity_ordered, unit_price, good, damaged}] }
  async createPurchaseOrder(payload) {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.purchaseOrders}`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  // Every PO on the page's filters (state, search) as CSV - one row per
  // product, with all its details. {id, filename}: just that one PO.
  async exportPurchaseOrders({ filename, ...params } = {}) {
    const response = await fetch(
      `${apiConfig.baseUrl}${API_ENDPOINTS.wms.purchaseOrders}export/${buildQuery(params)}`,
      { headers: authService.getAuthHeaders() }
    );
    if (!response.ok) throw new Error("Export failed");
    const blob = await response.blob();
    const url = window.URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename || `purchase_orders_${new Date().toISOString().slice(0, 10)}.csv`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.URL.revokeObjectURL(url);
  }

  // receipts: [{line, good, damaged}] - added to what's already received.
  // costs (optional): { logisticsCost, unitPrices: {lineId: price} } - the
  // Receive popup's editable costs, saved with (or without) a delivery.
  async receivePurchaseOrder(id, receipts, { logisticsCost, unitPrices } = {}) {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.purchaseOrderReceive(id)}`, {
      method: "POST",
      body: JSON.stringify({ receipts, logistics_cost: logisticsCost, unit_prices: unitPrices }),
    });
  }

  // One PO as a PDF (FynkTech + store name, details, products, costs).
  async downloadPurchaseOrderPdf(id, filename) {
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.purchaseOrderPdf(id)}`, {
      headers: authService.getAuthHeaders(),
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.detail || "Could not make the PDF");
    }
    const blob = await response.blob();
    const href = window.URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = href;
    link.download = filename || "purchase_order.pdf";
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.URL.revokeObjectURL(href);
  }

  // { sku, product_name, image_url } for an exact SKU, or null if there's none.
  // PO Import (backend wms/po_import.py): the file to fill in.
  async downloadPurchaseOrderTemplate() {
    return this._downloadCsv(
      `${apiConfig.baseUrl}${API_ENDPOINTS.wms.purchaseOrderImportTemplate}`,
      "po_import_template.csv"
    );
  }

  // Creates many POs from one CSV - a dry run unless apply. Returns
  // {pos, po_count, rows, new_suppliers, units_ordered, units_good,
  // problems, applied, created}.
  async importPurchaseOrders(file, { apply = false } = {}) {
    const body = new FormData();
    body.append("file", file);
    body.append("apply", apply ? "true" : "false");
    const { "Content-Type": _json, ...headers } = authService.getAuthHeaders();
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.purchaseOrderImport}`, {
      method: "POST",
      headers,
      body,
    });
  }

  async purchaseOrderProduct(sku) {
    const response = await fetch(
      `${apiConfig.baseUrl}${API_ENDPOINTS.wms.purchaseOrderProduct}${buildQuery({ sku })}`,
      { headers: authService.getAuthHeaders() }
    );
    if (response.status === 404) return null;
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Lookup failed");
    return data;
  }

  async syncPurchaseOrderProducts() {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.purchaseOrderSyncShopify}`, { method: "POST" });
  }

  // --- Stock ---
  // Returns DRF's paginated shape: {count, next, previous, results}.
  async listStock(params = {}) {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.stock}${buildQuery(params)}`);
  }

  async stockSummary(params = {}) {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.stockSummary}${buildQuery(params)}`);
  }

  // The Inventory page: {count, results, summary: {total, active, inactive,
  // out_of_stock}} - params: activity, search, page, page_size.
  async inventoryOverview(params = {}) {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.stockOverview}${buildQuery(params)}`);
  }

  // The Inventory table as a CSV - params: search, activity (the page's
  // search box and card).
  async exportInventory(params = {}) {
    const day = new Date().toISOString().slice(0, 10);
    return this._downloadCsv(
      `${apiConfig.baseUrl}${API_ENDPOINTS.wms.stockExport}${buildQuery(params)}`,
      `inventory_${day}.csv`
    );
  }

  // The same table as a PDF report (A4 landscape, every column and row) -
  // the same params as exportInventory.
  async exportInventoryPdf(params = {}) {
    return this._downloadPdf(API_ENDPOINTS.wms.stockExportPdf, params, "inventory_report");
  }

  // The Marketing Report PDF: what to restock, push, discount or stop
  // advertising - params: search, sku (the page's search box and tab).
  async downloadMarketingReport(params = {}) {
    return this._downloadPdf(API_ENDPOINTS.wms.marketingReportPdf, params, "marketing_report");
  }

  async _downloadPdf(endpoint, params, name) {
    const day = new Date().toISOString().slice(0, 10);
    const response = await fetch(`${apiConfig.baseUrl}${endpoint}${buildQuery(params)}`, {
      headers: authService.getAuthHeaders(),
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.detail || "Could not make the PDF");
    }
    const blob = await response.blob();
    const href = window.URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = href;
    link.download = `${name}_${day}.pdf`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.URL.revokeObjectURL(href);
  }

  // Sets each row's stock to its Available - a dry run unless apply.
  // Returns {rows, update, create, unchanged, error, applied, results}.
  async importInventory(file, { apply = false } = {}) {
    const body = new FormData();
    body.append("file", file);
    body.append("apply", apply ? "true" : "false");
    const { "Content-Type": _json, ...headers } = authService.getAuthHeaders();
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.stockImport}`, {
      method: "POST",
      headers,
      body,
    });
  }

  // One item's details: {item, orders, purchases, movements}.
  async inventoryReport(id) {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.stockReport(id)}`);
  }

  async downloadInventoryReport(id, filename) {
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.stockReport(id)}?export=csv`, {
      headers: authService.getAuthHeaders(),
    });
    if (!response.ok) throw new Error("Report download failed");
    const blob = await response.blob();
    const url = window.URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.URL.revokeObjectURL(url);
  }

  async downloadStockReportCsv({ dateFrom, dateTo } = {}) {
    const response = await fetch(
      `${apiConfig.baseUrl}${API_ENDPOINTS.wms.stockSummary}${buildQuery({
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
    link.download = `wms_report_${dateFrom || "all"}_to_${dateTo || "all"}.csv`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.URL.revokeObjectURL(url);
  }

  async createStockItem({ warehouse, sku, product_name, quantity = 0, reorder_level = 0 }) {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.stock}`, {
      method: "POST",
      body: JSON.stringify({ warehouse, sku, product_name, quantity, reorder_level }),
    });
  }

  // The Inventory page's "Stop If No Stock" switch: {enabled, stores}.
  async stopWithoutStock() {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.stopWithoutStock}`);
  }

  async setStopWithoutStock(enabled) {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.stopWithoutStock}`, {
      method: "POST",
      body: JSON.stringify({ enabled }),
    });
  }

  async importSkusFromOrders() {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.stockImportSkus}`, {
      method: "POST",
      body: JSON.stringify({}),
    });
  }

  async syncStockFromShopify() {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.stockSyncShopify}`, {
      method: "POST",
      body: JSON.stringify({}),
    });
  }

  // Push to Shopify: the confirmation summary, then the confirmed
  // changes sent back in small batches (each row's `expected` values).
  async shopifyPendingChanges() {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.stockShopifyPending}`);
  }

  // Multipart (images), so the JSON Content-Type from getAuthHeaders is
  // dropped and the browser sets the multipart boundary itself.
  async createStockItemOnShopify({ sku, product_name, price, quantity, reorder_level = 0, images = [] }) {
    const body = new FormData();
    body.append("sku", sku);
    body.append("product_name", product_name);
    body.append("price", price);
    body.append("quantity", quantity);
    body.append("reorder_level", reorder_level);
    images.forEach((file) => body.append("images", file));
    const { "Content-Type": _json, ...headers } = authService.getAuthHeaders();
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.stockCreateOnShopify}`, {
      method: "POST",
      headers,
      body,
    });
  }

  async pushChangesToShopify(changes) {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.stockPushShopify}`, {
      method: "POST",
      body: JSON.stringify({ changes }),
    });
  }

  // --- Movement ledger ---
  async listMovements(params = {}) {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.movements}${buildQuery(params)}`);
  }

  // --- Returns desk ---
  // Read-only - confirms a parcel is receivable before asking the
  // operator for its condition. Nothing is written until scanReturn.
  // trackingNumber is what the scan panel sends (the physical label's own
  // barcode); a table row's button sends its exact orderId (orderNumber only
  // labels the answer) - an order number alone can be on orders in several
  // stores in the Dispatch Hub / All Orders.
  async lookupReturn({ trackingNumber, orderNumber, orderId }) {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.returnLookup}`, {
      method: "POST",
      body: JSON.stringify({ tracking_number: trackingNumber, order_number: orderNumber, order_id: orderId }),
    });
  }

  // breakdown: [{key, good, damaged, lost}] per line (the receive popup) -
  // only good units are restocked. Without it, condition applies to all.
  // orderId: the lookup's order_id, so the receive is that exact order.
  async scanReturn({ trackingNumber, orderNumber, orderId, condition, breakdown, note = "" }) {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.returnScan}`, {
      method: "POST",
      body: JSON.stringify({
        tracking_number: trackingNumber,
        order_number: orderNumber,
        order_id: orderId,
        condition,
        breakdown,
        note,
      }),
    });
  }

  // Returns {results: [{order_number, success, reason?, restocked?}, ...]} -
  // one entry per requested order, successes and failures side by side.
  async bulkReceiveReturns({ orderNumbers, condition, note = "" }) {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.returnBulkReceive}`, {
      method: "POST",
      body: JSON.stringify({ order_numbers: orderNumbers, condition, note }),
    });
  }

  // Downloads a CSV from `url` (Export / Import sheet) under `filename`.
  async _downloadCsv(url, filename) {
    const response = await fetch(url, { headers: authService.getAuthHeaders() });
    if (!response.ok) throw new Error("Download failed");
    const blob = await response.blob();
    const href = window.URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = href;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.URL.revokeObjectURL(href);
  }

  // The desk's orders as a list - params: received (yes / no / ""), search,
  // search_field, date_from, date_to.
  async exportReturns(params = {}) {
    const day = new Date().toISOString().slice(0, 10);
    return this._downloadCsv(
      `${apiConfig.baseUrl}${API_ENDPOINTS.wms.returnExport}${buildQuery(params)}`,
      `returns_${day}.csv`
    );
  }

  // The Import file to fill in: every line of the orders Awaiting Scan.
  async downloadReturnsImportSheet(params = {}) {
    return this._downloadCsv(
      `${apiConfig.baseUrl}${API_ENDPOINTS.wms.returnImportSheet}${buildQuery(params)}`,
      "returns_import.csv"
    );
  }

  // SKU-wise Good / Damaged / Lost counts for many parcels - a dry run
  // unless apply. Returns {orders, ready, problems, received, results, ...}.
  async importReturns(file, { apply = false } = {}) {
    const body = new FormData();
    body.append("file", file);
    body.append("apply", apply ? "true" : "false");
    const { "Content-Type": _json, ...headers } = authService.getAuthHeaders();
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.returnImport}`, {
      method: "POST",
      headers,
      body,
    });
  }

  // --- Packing station ---
  // trackingNumber (scan panel) or orderId + orderNumber (table row button) -
  // see lookupReturn above.
  async scanPacked({ trackingNumber, orderNumber, orderId }) {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.packingScan}`, {
      method: "POST",
      body: JSON.stringify({ tracking_number: trackingNumber, order_number: orderNumber, order_id: orderId }),
    });
  }

  async bulkPack({ orderNumbers }) {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.wms.packingBulkPack}`, {
      method: "POST",
      body: JSON.stringify({ order_numbers: orderNumbers }),
    });
  }
}

export const wmsService = new WmsService();
export default wmsService;
