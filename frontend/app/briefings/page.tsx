import type { Metadata } from "next";

import { PageHeader, Tag, TextLink, formatDate } from "@/components/page";
import { apiGet } from "@/lib/api/client";

export const metadata: Metadata = { title: "Briefings" };

export default async function Briefings() {
  const briefings = await apiGet("/api/v1/briefings");
  return (
    <>
      <PageHeader title="Briefings">One a week, newest first.</PageHeader>
      {briefings.length === 0 && <p>No briefing has been published yet.</p>}
      <ul className="flex flex-col divide-y">
        {briefings.map((briefing) => (
          <li key={briefing.week_start} className="flex flex-wrap items-center gap-2 py-2">
            <TextLink href={`/briefings/${briefing.week_start}`}>
              Week of {formatDate(briefing.week_start)}
            </TextLink>
            <span className="text-sm text-muted-foreground">{briefing.claims} claims</span>
            {briefing.revision > 1 && <Tag>revision {briefing.revision}</Tag>}
            {briefing.mode === "ai" && <Tag>with interpretation</Tag>}
            {briefing.is_provisional && <Tag>provisional</Tag>}
          </li>
        ))}
      </ul>
    </>
  );
}
