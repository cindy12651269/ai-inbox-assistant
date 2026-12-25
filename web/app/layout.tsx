import type { Metadata } from "next";
import type { ReactNode } from "react";
import "./globals.css";

export const metadata: Metadata = { title: "AI Inbox & Document Assistant" };

// Every page is rendered per request: the CSP nonce differs each time, and a signed-in page is
// never shared between users (ADR 0026).
export const dynamic = "force-dynamic";

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body className="min-h-screen antialiased">{children}</body>
    </html>
  );
}
