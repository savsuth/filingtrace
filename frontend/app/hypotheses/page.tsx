import type { Metadata } from "next";

import { HypothesisCard } from "@/components/hypothesis";
import { PageHeader, Panel } from "@/components/page";
import { apiGet } from "@/lib/api/client";

export const metadata: Metadata = { title: "Hypotheses" };

export default async function Hypotheses() {
  const hypotheses = await apiGet("/api/v1/hypotheses");
  return (
    <>
      <PageHeader title="Hypotheses">
        Testable expectations, checked by code every quarter against conditions fixed in advance.
      </PageHeader>
      {hypotheses.length === 0 && (
        <Panel title="No hypotheses are being tracked">
          <p className="max-w-[72ch]">
            Hypotheses in a company report are suggestions. They are tested here once they are
            added to the tracked list.
          </p>
        </Panel>
      )}
      <Panel title="How a status is decided">
        <ul className="flex max-w-[75ch] list-disc flex-col gap-1.5 pl-5 text-sm">
          <li>Four supporting quarters in a row make a hypothesis supported.</li>
          <li>Two contradicting quarters make it unsupported, or reversed if it was supported.</li>
          <li>Each hypothesis sets how many quarters confirm or reject it.</li>
          <li>Anything known before it was written does not count.</li>
        </ul>
      </Panel>
      {hypotheses.map((hypothesis) => (
        <HypothesisCard key={hypothesis.slug} hypothesis={hypothesis} />
      ))}
    </>
  );
}
