import type { Metadata } from "next";

import { HypothesisCard } from "@/components/hypothesis";
import { PageHeader } from "@/components/page";
import { apiGet } from "@/lib/api/client";

export const metadata: Metadata = { title: "Hypotheses" };

export default async function Hypotheses() {
  const hypotheses = await apiGet("/api/v1/hypotheses");
  return (
    <>
      <PageHeader title="Hypotheses">
        Each is tested by code on one metric, every quarter, against conditions fixed when it was
        written down. Four supporting quarters in a row make it supported; two against make it
        unsupported, or reversed if it was supported. Its own counts confirm or reject it, and what
        was known before it was written never counts.
      </PageHeader>
      {hypotheses.length === 0 && <p>No hypotheses are configured.</p>}
      {hypotheses.map((hypothesis) => (
        <HypothesisCard key={hypothesis.slug} hypothesis={hypothesis} />
      ))}
    </>
  );
}
