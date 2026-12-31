import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  poweredByHeader: false,
  // `next dev` prints request URLs, and this one holds a one-time sign-in code.
  // It also prints the arguments of Server Functions: passwords, and contacts being imported.
  logging: {
    incomingRequests: { ignore: [/\/auth\/callback/, /[?&]code=/] },
    serverFunctions: false,
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          // Not "no-referrer": browsers then send `Origin: null`, which Server Actions refuse.
          { key: "Referrer-Policy", value: "same-origin" },
        ],
      },
    ];
  },
};

export default nextConfig;
