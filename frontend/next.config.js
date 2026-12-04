const supabaseUrl = (process.env.NEXT_PUBLIC_SUPABASE_URL || "").replace(/\/+$/, "");

/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  // Some internet providers block Supabase's addresses, so a browser on
  // them can't reach Supabase Auth ("Failed to fetch" on login). The browser
  // calls this site at /sb/auth/v1/... instead (lib/supabaseClient.js) and
  // the request is forwarded to Supabase from here. Only Auth is forwarded;
  // no key is added here, the browser sends the same public anon key as before.
  async rewrites() {
    if (!supabaseUrl) return [];
    return [
      { source: "/sb/auth/v1/:path*", destination: `${supabaseUrl}/auth/v1/:path*` },
    ];
  },
};

module.exports = nextConfig;
