import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  output: "standalone",
  reactStrictMode: true,
  async redirects() {
    return [
      {
        source: "/uploads",
        destination: "/datasources?tab=files",
        permanent: false,
      },
    ];
  },
};

export default nextConfig;
