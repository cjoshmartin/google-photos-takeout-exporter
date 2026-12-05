import type { NextConfig } from "next";

// Built to plain files (web/out) that the Python dashboard serves; all data comes from its /api routes.
const nextConfig: NextConfig = {
  output: "export",
  images: { unoptimized: true },
  reactStrictMode: true,
};

export default nextConfig;
