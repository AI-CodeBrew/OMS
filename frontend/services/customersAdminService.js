import apiConfig from "../config/apiConfig";
import { API_ENDPOINTS } from "../constants/apiEndpoints";
import authService from "./authService";

// Same envelope convention as the other admin services: {success: false,
// error} with a 4xx, so a falsy success is an error even on a 200.
async function request(url) {
  const response = await fetch(url, { headers: authService.getAuthHeaders() });
  const data = await response.json().catch(() => ({}));
  if (!response.ok || data.success === false) {
    throw new Error(data.error || data.detail || "Request failed");
  }
  return data;
}

// The super admin's Customers page (backend oms.customers): one customer per
// phone number, across every store, with their delivery ratio.
const customersAdminService = {
  // {q, ratio: low|mid|good|new, store, min_orders, ordering, page, page_size}
  // -> {count, page, page_size, results, summary}
  list(params = {}) {
    const qs = new URLSearchParams();
    Object.entries(params).forEach(([key, value]) => {
      if (value !== undefined && value !== null && value !== "") qs.set(key, String(value));
    });
    const suffix = qs.toString() ? `?${qs}` : "";
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.admin.customers}${suffix}`);
  },

  // -> {customer, stores, orders, orders_shown, low_ratio, good_ratio}
  get(phone) {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.admin.customer(phone)}`);
  },
};

export default customersAdminService;
