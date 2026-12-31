import type { Metadata } from "next";
import { Archivo, Geist_Mono } from "next/font/google";
import Link from "next/link";

import { MainNav } from "@/components/nav";
import { apiGet } from "@/lib/api/client";
import { isOwnCopy } from "@/lib/api/manage";

import "./globals.css";

const archivo = Archivo({
  variable: "--font-archivo",
  subsets: ["latin"],
  axes: ["wdth"],
});

const geistMono = Geist_Mono({
  variable: "--font-geist-mono",
  subsets: ["latin"],
});

export const metadata: Metadata = {
  title: { default: "FilingTrace", template: "%s | FilingTrace" },
  description: "Analysis of quarterly and annual SEC filings. Each figure is linked to its source filing.",
};

// Every page shows what the database holds now.
export const dynamic = "force-dynamic";

async function Banner() {
  const status = await apiGet("/api/v1/status").catch(() => null);
  if (status === null) {
    return (
      <p role="alert" className="bg-destructive px-4 py-2 text-center text-sm text-white">
        Data is currently unavailable. Verify that the API and database are running.
      </p>
    );
  }
  if (!status.is_synthetic) return null;
  return (
    <p
      role="note"
      data-testid="synthetic-banner"
      className="bg-amber-200 px-4 py-2 text-center text-sm text-amber-950"
    >
      <strong>Synthetic data.</strong> All companies and figures are fictitious.
    </p>
  );
}

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html
      lang="en"
      className={`${archivo.variable} ${geistMono.variable} h-full antialiased`}
    >
      <body className="flex min-h-full flex-col">
        <Banner />
        <div className="page-grid bg-ink text-ink-foreground">
          <div className="flex flex-wrap items-center justify-between gap-x-8 gap-y-2 py-3">
            <Link href="/" className="type-wide text-base font-bold">
              FilingTrace
            </Link>
            <MainNav own={isOwnCopy()} />
          </div>
        </div>
        <main className="page-grid flex-1 pb-16">{children}</main>
        <footer className="page-grid border-t py-5 text-xs text-muted-foreground">
          <p>Figures come from SEC filings. This site does not provide investment advice.</p>
        </footer>
      </body>
    </html>
  );
}
