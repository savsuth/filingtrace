import type { Metadata } from "next";

import { PageHeader, Panel, Tag, TextLink, formatDate } from "@/components/page";
import { apiGet } from "@/lib/api/client";

export const metadata: Metadata = { title: "Briefings" };

export default async function Briefings() {
  const briefings = await apiGet("/api/v1/briefings");
  return (
    <>
      <PageHeader title="Briefings">Weekly summaries of new filings and the resulting changes, most recent first.</PageHeader>
      <Panel>
        {briefings.length === 0 && <p>No briefing has been published.</p>}
        <ul className="flex flex-col divide-y">
          {briefings.map((briefing) => (
            <li
              key={briefing.week_start}
              className="flex flex-wrap items-center gap-x-4 gap-y-1.5 py-3.5 first:pt-0 last:pb-0"
            >
              <span className="font-medium">
                <TextLink href={`/briefings/${briefing.week_start}`}>
                  Week of {formatDate(briefing.week_start)}
                </TextLink>
              </span>
              <span className="text-sm text-muted-foreground">
                {briefing.claims} {briefing.claims === 1 ? "statement" : "statements"}
              </span>
              <span className="flex flex-wrap gap-1.5">
                {briefing.revision > 1 && <Tag>Revision {briefing.revision}</Tag>}
                {briefing.mode === "ai" && <Tag>With AI interpretation</Tag>}
                {briefing.is_provisional && <Tag>Provisional</Tag>}
              </span>
            </li>
          ))}
        </ul>
      </Panel>
    </>
  );
}
