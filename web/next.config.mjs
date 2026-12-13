/** @type {import('next').NextConfig} */
const nextConfig = {
  // Next buffers proxied request bodies (default 10MB); match the backend's largest upload (2GB dataset).
  experimental: {
    middlewareClientMaxBodySize: "2gb",
  },
  async rewrites() {
    const origin = process.env.BACKEND_ORIGIN || "http://localhost:8000";
    return [
      {
        source: "/api/v1/:path*",
        destination: `${origin}/api/v1/:path*`,
      },
      {
        source: "/healthz",
        destination: `${origin}/healthz`,
      },
    ];
  },
};

export default nextConfig;
