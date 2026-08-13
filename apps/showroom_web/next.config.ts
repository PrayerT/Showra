import type { NextConfig } from "next";

const publicApiProxyBase = process.env.SHOWRA_PUBLIC_API_PROXY_BASE_URL?.replace(/\/$/, "");

const nextConfig: NextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  output: "standalone",
  allowedDevOrigins: ["127.0.0.1", "localhost", "192.168.31.32"],
  async rewrites() {
    if (!publicApiProxyBase) return [];
    const target = new URL(publicApiProxyBase);
    if (
      !["http:", "https:"].includes(target.protocol) ||
      target.username ||
      target.password ||
      target.search ||
      target.hash
    ) {
      throw new Error("SHOWRA_PUBLIC_API_PROXY_BASE_URL must be one fixed HTTP(S) origin/path");
    }
    return [
      {
        source: "/api/v1/public/:path*",
        destination: `${publicApiProxyBase}/public/:path*`,
      },
    ];
  },
};

export default nextConfig;
