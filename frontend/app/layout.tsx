import type { Metadata } from "next";
import { Geist, Geist_Mono } from "next/font/google";
import Link from "next/link";

import { apiGet } from "@/lib/api/client";

import "./globals.css";

const geistSans = Geist({
  variable: "--font-geist-sans",
  subsets: ["latin"],
});

const geistMono = Geist_Mono({
  variable: "--font-geist-mono",
  subsets: ["latin"],
});

export const metadata: Metadata = {
  title: { default: "weekly-intel", template: "%s | weekly-intel" },
  description: "Evidence-backed weekly company and industry intelligence.",
};

// Every page shows what the database holds now.
export const dynamic = "force-dynamic";

const PAGES = [
  ["/", "Overview"],
  ["/briefings", "Briefings"],
  ["/peers", "Peers"],
  ["/hypotheses", "Hypotheses"],
  ["/coverage", "Coverage"],
];

async function Banner() {
  const status = await apiGet("/api/v1/status").catch(() => null);
  if (status === null) {
    return (
      <p role="alert" className="border-b border-destructive px-6 py-2 text-sm">
        The API or its database cannot be reached.
      </p>
    );
  }
  if (!status.is_synthetic) return null;
  return (
    <p
      role="note"
      data-testid="synthetic-banner"
      className="border-b border-amber-500 bg-amber-100 px-6 py-2 text-sm text-amber-950"
    >
      <strong>Synthetic data.</strong> Every company and number here is invented. Not research.
    </p>
  );
}

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html
      lang="en"
      className={`${geistSans.variable} ${geistMono.variable} h-full antialiased`}
    >
      <body className="flex min-h-full flex-col">
        <Banner />
        <nav aria-label="Main" className="flex flex-wrap gap-x-5 gap-y-1 border-b px-6 py-3 text-sm">
          <span className="font-semibold">weekly-intel</span>
          {PAGES.map(([href, name]) => (
            <Link key={href} href={href} className="text-muted-foreground hover:text-foreground">
              {name}
            </Link>
          ))}
        </nav>
        <main className="mx-auto flex w-full max-w-5xl flex-col gap-6 p-6">{children}</main>
      </body>
    </html>
  );
}
