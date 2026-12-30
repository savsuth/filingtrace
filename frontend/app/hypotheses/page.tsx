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
        Predictions, as distinct from findings. Each is tested against every new quarter under rules set when it was recorded.
      </PageHeader>
      {hypotheses.length === 0 && (
        <Panel title="No hypotheses are being tracked">
          <p className="max-w-[72ch]">
            Hypotheses in a company report are proposals. They are tested on this page after they have been added to the tracked list.
          </p>
        </Panel>
      )}
      <Panel title="Determination of status">
        <ul className="flex max-w-[75ch] list-disc flex-col gap-1.5 pl-5 text-sm">
          <li>The number of quarters required to confirm or reject a hypothesis is set in advance.</li>
          <li>Until that number is reached, the status reflects the most recent quarters. Four consecutive supporting quarters result in the status Supported.</li>
          <li>Only quarters reported after the hypothesis was recorded are counted. Earlier quarters are shown as background.</li>
          <li>If neither number is reached within the time limit, the result is inconclusive.</li>
        </ul>
      </Panel>
      {hypotheses.map((hypothesis) => (
        <HypothesisCard key={hypothesis.slug} hypothesis={hypothesis} />
      ))}
    </>
  );
}
