import apiConfig from "../config/apiConfig";
import authService from "./authService";

const SHOPIFY_BASE = "/api/integrations/shopify";
const SMARTLANE_BASE = "/api/integrations/smartlane";

// The Shopify app's connector service (fynk-tech-ai/backend-fastapi) - a
// separate deployment from the Django API above, sharing the same Supabase
// login, used only for the install handoff (reserve a store, then promote
// the staged install once the merchant is back from Shopify).
const FASTAPI_BASE_URL = process.env.NEXT_PUBLIC_FASTAPI_BASE_URL || "http://localhost:8001";

class IntegrationsService {
  // Reserves `shop_domain` for this organization, then returns the Shopify
  // install URL to redirect the browser to.
  async startShopifyConnect(shop_domain) {
    const response = await fetch(`${FASTAPI_BASE_URL}${SHOPIFY_BASE}/start`, {
      method: "POST",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify({ shop_domain }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to start Shopify install");
    return data;
  }

  // Promotes a staged install (already carrying this org's token, captured
  // by fynk-tech-ai's OAuth callback) into a real connection. Safe to call
  // even if there's nothing pending - the caller only invokes this right
  // after returning from a successful Shopify install.
  async finalizeShopifyConnect() {
    const response = await fetch(`${FASTAPI_BASE_URL}${SHOPIFY_BASE}/pending`, {
      method: "POST",
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to finish connecting Shopify");
    return data;
  }

  async getShopifyStatus() {
    const response = await fetch(`${apiConfig.baseUrl}${SHOPIFY_BASE}/`, {
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to load integration status");
    return data;
  }

  // client_id (+ optional refresh_token): the store's own Dev Dashboard app,
  // whose 1-hour token OMS renews itself (backend _connect_own_app).
  async connectShopify({ shop_domain, access_token, webhook_secret, client_id = "", refresh_token = "" }) {
    const response = await fetch(`${apiConfig.baseUrl}${SHOPIFY_BASE}/`, {
      method: "POST",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify({ shop_domain, access_token, webhook_secret, client_id, refresh_token }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to connect Shopify");
    return data;
  }

  async testConnection({ shop_domain, access_token }) {
    const response = await fetch(`${apiConfig.baseUrl}${SHOPIFY_BASE}/test/`, {
      method: "POST",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify({ shop_domain, access_token }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.success) throw new Error(data.detail || "Connection test failed");
    return data;
  }

  async setAutoSyncOrders(enabled) {
    const response = await fetch(`${apiConfig.baseUrl}${SHOPIFY_BASE}/`, {
      method: "PATCH",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify({ auto_sync_orders: enabled }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to update setting");
    return data;
  }

  async setPushStatusToShopify(enabled) {
    const response = await fetch(`${apiConfig.baseUrl}${SHOPIFY_BASE}/`, {
      method: "PATCH",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify({ push_status_to_shopify: enabled }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to update setting");
    return data;
  }

  // One batch of "Push all statuses now" - post the previous batch's `next`
  // as `after` until it comes back null.
  async pushShopifyStatuses(after = "") {
    const response = await fetch(`${apiConfig.baseUrl}${SHOPIFY_BASE}/push-statuses/`, {
      method: "POST",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify({ after }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to push statuses to Shopify");
    return data;
  }

  async setWebhooksActive(enabled) {
    const response = await fetch(`${apiConfig.baseUrl}${SHOPIFY_BASE}/`, {
      method: "PATCH",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify({ webhooks_active: enabled }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to update webhooks");
    return data;
  }

  async disconnect() {
    const response = await fetch(`${apiConfig.baseUrl}${SHOPIFY_BASE}/`, {
      method: "DELETE",
      headers: authService.getAuthHeaders(),
    });
    if (!response.ok) throw new Error("Failed to disconnect");
  }

  async syncNow({ full = false, dateFrom, dateTo, ranges } = {}) {
    const response = await fetch(`${apiConfig.baseUrl}${SHOPIFY_BASE}/sync/`, {
      method: "POST",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify({
        full,
        date_from: dateFrom || undefined,
        date_to: dateTo || undefined,
        ranges: ranges?.length ? ranges : undefined,
      }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Sync failed");
    return data;
  }

  async getSyncJobStatus() {
    const response = await fetch(`${apiConfig.baseUrl}${SHOPIFY_BASE}/sync/`, {
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to load sync status");
    return data;
  }

  async checkGaps() {
    const response = await fetch(`${apiConfig.baseUrl}${SHOPIFY_BASE}/gaps/`, {
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to check for missing orders");
    return data;
  }

  async cancelSync() {
    const response = await fetch(`${apiConfig.baseUrl}${SHOPIFY_BASE}/sync/`, {
      method: "DELETE",
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to cancel sync");
    return data;
  }

  async getSmartlaneStatus() {
    const response = await fetch(`${apiConfig.baseUrl}${SMARTLANE_BASE}/`, {
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to load integration status");
    return data;
  }

  async connectSmartlane({ api_key, store_warehouse_code }) {
    const response = await fetch(`${apiConfig.baseUrl}${SMARTLANE_BASE}/`, {
      method: "POST",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify({ api_key, store_warehouse_code }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to connect Smartlane");
    return data;
  }

  async updateSmartlaneWarehouse(store_warehouse_code) {
    const response = await fetch(`${apiConfig.baseUrl}${SMARTLANE_BASE}/`, {
      method: "PATCH",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify({ store_warehouse_code }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to save warehouse code");
    return data;
  }

  // Runs the Smartlane status poll for this org on demand - the same pull
  // the scheduled poller does, for when you'd rather not wait for a webhook.
  // Kicks off a background sync job and returns immediately (HTTP 202) -
  // poll getSmartlaneSyncJobStatus() for progress, same pattern as Shopify's
  // syncNow/getSyncJobStatus above.
  async syncSmartlane() {
    const response = await fetch(`${apiConfig.baseUrl}${SMARTLANE_BASE}/sync/`, {
      method: "POST",
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to start Smartlane sync");
    return data;
  }

  async getSmartlaneSyncJobStatus() {
    const response = await fetch(`${apiConfig.baseUrl}${SMARTLANE_BASE}/sync/`, {
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to load sync status");
    return data;
  }

  async cancelSmartlaneSync() {
    const response = await fetch(`${apiConfig.baseUrl}${SMARTLANE_BASE}/sync/`, {
      method: "DELETE",
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to cancel sync");
    return data;
  }

  async getSmartlaneWarehouses() {
    const response = await fetch(`${apiConfig.baseUrl}${SMARTLANE_BASE}/warehouses/`, {
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to load warehouses");
    return data;
  }

  async disconnectSmartlane() {
    const response = await fetch(`${apiConfig.baseUrl}${SMARTLANE_BASE}/`, {
      method: "DELETE",
      headers: authService.getAuthHeaders(),
    });
    if (!response.ok) throw new Error("Failed to disconnect");
  }

  // --- OMS Courier (Smartlane business onboarding) ---
  async getOmsCourierOnboarding() {
    const response = await fetch(`${apiConfig.baseUrl}/api/integrations/oms-courier/`, {
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to load courier onboarding");
    return data;
  }

  // Dropdown lists for the business-details form: the courier's accepted
  // industries, its city names (suggestions) and Pakistan's provinces.
  async getOmsCourierKycOptions() {
    const response = await fetch(`${apiConfig.baseUrl}/api/integrations/oms-courier/options/`, {
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to load form options");
    return data;
  }

  async submitOmsCourierOnboarding(payload) {
    const response = await fetch(`${apiConfig.baseUrl}/api/integrations/oms-courier/`, {
      method: "POST",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify(payload),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to submit request");
    return data;
  }

  // --- Which couriers FynkTech ships this store's orders with, through
  // FynkTech's own accounts (see backend integrations/oms_courier_views.py) ---
  async getOmsCourierCouriers() {
    const response = await fetch(`${apiConfig.baseUrl}/api/integrations/oms-courier/couriers/`, {
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || data.detail || "Failed to load couriers");
    return data;
  }

  // What a courier's request form picks from - PostEx: { cities, address_types }; BarqRaftar and Leopards: { cities: [{id, name}] }.
  async getOmsCourierCourierOptions(courier) {
    const response = await fetch(
      `${apiConfig.baseUrl}/api/integrations/oms-courier/couriers/${encodeURIComponent(courier)}/options/`,
      { headers: authService.getAuthHeaders() }
    );
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || data.detail || "Failed to load the form");
    return data;
  }

  // body: { is_enabled, ...form fields } - PostEx's address form, or
  // store_name / phone / pickup_address for the others.
  async saveOmsCourierCourier(courier, body) {
    const response = await fetch(
      `${apiConfig.baseUrl}/api/integrations/oms-courier/couriers/${encodeURIComponent(courier)}/`,
      {
        method: "PUT",
        headers: authService.getAuthHeaders(),
        body: JSON.stringify(body),
      }
    );
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || data.detail || "Failed to save");
    return data.courier;
  }

  // Pulls the latest status of this store's PostEx / BarqRaftar orders from
  // FynkTech's account right now -> { checked, updated }.
  async syncOmsCourierCourier(courier) {
    const response = await fetch(
      `${apiConfig.baseUrl}/api/integrations/oms-courier/couriers/${encodeURIComponent(courier)}/sync/`,
      { method: "POST", headers: authService.getAuthHeaders() }
    );
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || data.detail || "Sync failed");
    return data;
  }

  // --- Webhook / warehouse-edit / finance requests (need super-admin OK
  // before they reach Smartlane - see SmartlaneRequestsView) ---
  async getOmsCourierRequests(type) {
    const qs = type ? `?type=${encodeURIComponent(type)}` : "";
    const response = await fetch(`${apiConfig.baseUrl}/api/integrations/oms-courier/requests/${qs}`, {
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to load requests");
    return data;
  }

  async submitOmsCourierRequest(requestType, payload) {
    const response = await fetch(`${apiConfig.baseUrl}/api/integrations/oms-courier/requests/`, {
      method: "POST",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify({ request_type: requestType, payload }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to submit request");
    return data;
  }

  // Read-only list of warehouses already provisioned for the caller's own
  // store - what the edit/revoke request form picks from.
  async getOmsCourierWarehouses() {
    const response = await fetch(`${apiConfig.baseUrl}/api/integrations/oms-courier/warehouses/`, {
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to load warehouses");
    return data;
  }

  // Read-only finance product catalog for the caller's own store.
  async getOmsCourierFinance() {
    const response = await fetch(`${apiConfig.baseUrl}/api/integrations/oms-courier/finance/`, {
      headers: authService.getAuthHeaders(),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Failed to load finance products");
    return data;
  }

  // Consignment create/track/cancel, Airway Bill, Load Sheet, Shipper
  // Advise - one dispatcher, mirroring the admin API Explorer but always
  // scoped to the caller's own store (see SmartlaneShipmentActionView).
  async runOmsCourierShipmentAction(action, params) {
    const response = await fetch(`${apiConfig.baseUrl}/api/integrations/oms-courier/shipments/`, {
      method: "POST",
      headers: authService.getAuthHeaders(),
      body: JSON.stringify({ action, params }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Request failed");
    return data;
  }
}

export const integrationsService = new IntegrationsService();
export default integrationsService;
