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
        Predictions, not findings. Each one is tested against every new quarter, by rules fixed when it was written.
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
          <li>Each hypothesis sets in advance how many quarters would confirm or reject it.</li>
          <li>Until then, it is strengthening or weakening. Four supporting quarters in a row make it supported.</li>
          <li>Only quarters reported after it was written count. Earlier ones are shown as background.</li>
          <li>If neither number is reached in time, the result is inconclusive.</li>
        </ul>
      </Panel>
      {hypotheses.map((hypothesis) => (
        <HypothesisCard key={hypothesis.slug} hypothesis={hypothesis} />
      ))}
    </>
  );
}
