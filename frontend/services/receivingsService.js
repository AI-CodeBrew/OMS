import apiConfig from "../config/apiConfig";
import { API_ENDPOINTS } from "../constants/apiEndpoints";
import authService from "./authService";

// A store's Receivings page - OMS, below Critical Orders (backend
// oms/receivings_api.py): load sheet / return / inventory receiving
// pictures, kept in Bunny. An organization's stores share them.
async function request(url, options = {}) {
  const headers = { ...authService.getAuthHeaders(), ...(options.headers || {}) };
  // A file upload (FormData) must go without Content-Type, so the browser
  // sets multipart with its boundary. getAuthHeaders' "application/json"
  // used to be put back here, and the server read the pictures as JSON:
  // "JSON parse error - 'utf-8' codec can't decode byte 0xff" (2026-11-23).
  if (options.body instanceof FormData) delete headers["Content-Type"];
  const response = await fetch(url, { ...options, headers });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.error || data.detail || "Request failed");
  }
  return data;
}

// A FormData upload with progress - fetch() can't report how much of the
// body has gone yet, an XMLHttpRequest can. onProgress(fraction 0..1).
function uploadWithProgress(url, form, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    const headers = { ...authService.getAuthHeaders() };
    delete headers["Content-Type"]; // the browser sets the multipart boundary
    Object.entries(headers).forEach(([key, value]) => {
      if (value !== undefined && value !== null) xhr.setRequestHeader(key, value);
    });
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && onProgress) onProgress(event.loaded / event.total);
    };
    xhr.onload = () => {
      let data = {};
      try {
        data = JSON.parse(xhr.responseText || "{}");
      } catch {
        data = {};
      }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data);
      else reject(new Error(data.error || data.detail || "Request failed"));
    };
    xhr.onerror = () => reject(new Error("Failed to fetch - check the connection and try again."));
    xhr.send(form);
  });
}

const receivingsService = {
  // {receivings, counts, couriers, grouped} - in the Dispatch Hub also
  // {hub: true, stores: [{id, name}]}. store (Hub only): "" every one,
  // "hub" the Hub's own, or a store's id.
  list(kind = "", store = "") {
    const params = new URLSearchParams();
    if (kind) params.set("kind", kind);
    if (store) params.set("store", store);
    const qs = params.toString() ? `?${params}` : "";
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.receivings}${qs}`);
  },

  // files: File[] from the gallery picker. store (Hub only): "hub" for the
  // Hub's own, or a Hub store's id. onProgress(fraction): how much of the
  // upload has gone. Answers {receiving}.
  create({ kind, courier, receivedOn, note, files, store, onProgress }) {
    const form = new FormData();
    form.append("kind", kind);
    form.append("courier", courier || "");
    form.append("received_on", receivedOn || "");
    form.append("note", note || "");
    if (store) form.append("store", store);
    files.forEach((file) => form.append("images", file, file.name));
    // No Content-Type: the browser sets the multipart boundary itself.
    return uploadWithProgress(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.receivings}`, form, onProgress);
  },

  remove(id) {
    return request(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.receiving(id)}`, { method: "DELETE" });
  },

  // The storage zone is private, so a picture is fetched with the login's
  // headers and shown from a blob: URL (revoke it when done). The error
  // carries the HTTP status (404 = really not in storage); a dropped
  // connection has none. `signal` cancels it.
  async imageUrl(id, { signal } = {}) {
    const response = await fetch(`${apiConfig.baseUrl}${API_ENDPOINTS.oms.receivingImage(id)}`, {
      headers: authService.getAuthHeaders(),
      signal,
    });
    if (!response.ok) {
      const error = new Error("Couldn't load the picture");
      error.status = response.status;
      throw error;
    }
    return URL.createObjectURL(await response.blob());
  },
};

export default receivingsService;
