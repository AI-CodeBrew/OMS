import { createClient } from "@supabase/supabase-js";

const supabaseUrl = process.env.NEXT_PUBLIC_SUPABASE_URL;
const supabaseAnonKey = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;

// Same path as the rewrite in next.config.js.
const PROXY_PATH = "/sb";

let client = null;

// Sends Supabase Auth requests through this site instead of straight to
// supabase.co, which some internet providers block. Only Auth (/auth/v1/)
// goes this way, matching the rewrite. The client keeps the real Supabase
// URL, so the saved session (keyed by that URL) still works.
function fetchViaOwnSite(input, init) {
  const base = supabaseUrl.replace(/\/+$/, "");
  const url =
    typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
  if (typeof window === "undefined" || !url.startsWith(`${base}/auth/v1/`)) {
    return fetch(input, init);
  }
  const proxied = `${window.location.origin}${PROXY_PATH}${url.slice(base.length)}`;
  if (typeof Request !== "undefined" && input instanceof Request) {
    return fetch(new Request(proxied, input), init);
  }
  return fetch(proxied, init);
}

export function getSupabaseBrowserClient() {
  if (!supabaseUrl || !supabaseAnonKey) {
    throw new Error(
      "NEXT_PUBLIC_SUPABASE_URL and NEXT_PUBLIC_SUPABASE_ANON_KEY are required"
    );
  }
  if (!client) {
    client = createClient(supabaseUrl, supabaseAnonKey, {
      global: { fetch: fetchViaOwnSite },
    });
  }
  return client;
}

export default getSupabaseBrowserClient;
