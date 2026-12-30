import type { Metadata } from "next";

import { Developments, Divergences, Risks, risksOf, withData } from "@/components/comparison";
import { statusInWords } from "@/components/hypothesis";
import { SectionNav } from "@/components/nav";
import { PageHeader, Panel, TextLink, formatDate, monthsOf } from "@/components/page";
import { apiGet } from "@/lib/api/client";

export const metadata: Metadata = { title: "Intelligence" };

export default async function Intelligence() {
  const [comparison, status, hypotheses] = await Promise.all([
    apiGet("/api/v1/comparison"),
    apiGet("/api/v1/status"),
    apiGet("/api/v1/hypotheses"),
  ]);
  if (comparison === null || withData(comparison).length === 0) {
    return (
      <>
        <PageHeader title="Intelligence" />
        <Panel>
          <p>Nothing to compare yet. Figures appear once a filing is processed.</p>
        </Panel>
      </>
    );
  }
  const week = status.latest_briefing_week;
  const known = withData(comparison);
  const risks = risksOf(comparison);
  return (
    <>
      <PageHeader title="Intelligence">
        What the companies have in common, where they part ways, and which figures deserve a second
        look.{" "}
        <span data-testid="consolidated-status">
          {known.length} of {comparison.members.length} companies have data.
          {comparison.calendar_quarter &&
            ` Compared on ${monthsOf(comparison.calendar_quarter)}, the latest period most have reported.`}
        </span>{" "}
        {week && (
          <TextLink href={`/briefings/${week}`}>Read the briefing for the week of {formatDate(week)}</TextLink>
        )}
      </PageHeader>
      <div className="bleed page-grid sticky top-0 z-10 -mt-6 border-b bg-card">
        <SectionNav
          label="On this page"
          sections={[
            ["developments", "Shared developments"],
            ["differences", "Differences"],
            ["risks", "Risks"],
            ["hypotheses", "Hypotheses"],
          ]}
        />
      </div>
      <Panel
        title="Shared developments"
        id="developments"
        note="A move counts as shared only if at least three companies can be compared and two thirds of them made it."
        actions={<TextLink href="/peers#measures">See all figures</TextLink>}
      >
        <Developments items={comparison.developments} />
      </Panel>
      <Panel title="Differences between companies"
        id="differences"
        note="Measures that rose clearly at one company and fell clearly at another.">
        {comparison.divergences.length > 0 ? (
          <Divergences items={comparison.divergences} />
        ) : (
          <p>
            {known.length < 2
              ? "A difference needs at least two companies with data."
              : "No measure moved clearly in opposite directions at two companies."}
          </p>
        )}
      </Panel>
      <Panel
        title="Risks in the figures"
        id="risks"
        note="Figures of one company that pull against each other. These use the company's newest quarter, which can be later than the one compared above."
      >
        {risks.length > 0 ? (
          <Risks items={risks} />
        ) : (
          <p>No company shows figures that pull against each other.</p>
        )}
      </Panel>
      <Panel
        title="Hypotheses"
        id="hypotheses"
        note="Predictions that the next reports will test."
        actions={<TextLink href="/hypotheses">See the evidence</TextLink>}
      >
        {hypotheses.length === 0 ? (
          <p>No hypothesis is being tracked.</p>
        ) : (
          <ul className="flex flex-col gap-3">
            {hypotheses.map((item) => (
              <li key={item.slug} className="grid gap-x-6 @2xl:grid-cols-[9rem_1fr]">
                <span className="text-sm font-medium">{statusInWords(item.status)}</span>
                <TextLink href={`/hypotheses#${item.slug}`}>{item.statement}</TextLink>
              </li>
            ))}
          </ul>
        )}
      </Panel>
    </>
  );
}
