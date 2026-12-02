/** @type {import('next').NextConfig} */
const backend = process.env.BACKEND_URL || "http://localhost:8000";

const nextConfig = {
  output: "standalone",
  reactStrictMode: true,
  poweredByHeader: false,
  experimental: {
    // Sending an application email (Google token refresh + uploading the resume to Gmail)
    // can take longer than the 30 s default, which made the proxy drop the connection.
    proxyTimeout: 120_000,
  },
  async rewrites() {
    // Browser talks to the same origin; Next proxies /api/* to FastAPI (no CORS needed).
    return [{ source: "/api/:path*", destination: `${backend}/api/:path*` }];
  },
  async headers() {
    return [{
      source: "/(.*)",
      headers: [
        { key: "X-Content-Type-Options", value: "nosniff" },
        { key: "X-Frame-Options", value: "DENY" },
        { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
      ],
    }];
  },
};
export default nextConfig;
