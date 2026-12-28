import type { Metadata } from "next";

import {
  BusinessLines,
  ComparisonLimits,
  ComparisonTable,
  Developments,
  Divergences,
  Risks,
  risksOf,
  withData,
} from "@/components/comparison";
import { SectionNav } from "@/components/nav";
import { ClaimList, PageHeader, Panel, TextLink, formatDate } from "@/components/page";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import { apiGet, apiGetOrNull } from "@/lib/api/client";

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
  const [briefing, ...reports] = await Promise.all([
    week ? apiGetOrNull("/api/v1/briefings/{week}", { path: { week } }) : null,
    ...comparison.members.map((member) =>
      apiGetOrNull("/api/v1/companies/{ticker}/report", { path: { ticker: member.ticker } }),
    ),
  ]);
  const known = withData(comparison);
  const risks = risksOf(comparison);
  const lines = comparison.specific.filter((company) => company.lines.length > 0);
  const developments = briefing?.sections.find((section) => section.number === 2)?.claims ?? [];
  return (
    <>
      <PageHeader title={comparison.name}>
        <span data-testid="consolidated-status">
          {known.length} of {comparison.members.length} companies have data.
          {comparison.calendar_quarter &&
            ` Fiscal quarters nearest calendar ${comparison.calendar_quarter}.`}
        </span>
      </PageHeader>
      <div className="bleed page-grid sticky top-0 z-10 -mt-6 border-b bg-card">
        <SectionNav
          label="On this page"
          sections={[
            ["companies", "Companies"],
            ["developments", "Industry developments"],
            ["differences", "Differences"],
            ["risks", "Risks"],
            ...(lines.length > 0 ? ([["business", "Business lines"]] as [string, string][]) : []),
            ["measures", "All measures"],
            ["hypotheses", "Hypotheses"],
            ["limits", "Limits"],
          ]}
        />
      </div>
      <Panel title="Companies" id="companies">
        <Table>
          <thead>
            <TableRow className="hover:bg-transparent">
              <TableHead className="pl-0">Company</TableHead>
              <TableHead>Quarter compared</TableHead>
              <TableHead>Latest quarter</TableHead>
              <TableHead>Report</TableHead>
            </TableRow>
          </thead>
          <tbody>
            {comparison.members.map((member, index) => (
              <TableRow key={member.ticker}>
                <TableCell className="pl-0 font-medium">
                  <TextLink href={`/companies/${member.ticker}`}>{member.name}</TextLink>
                </TableCell>
                <TableCell>
                  {member.quarter ?? <span className="text-muted-foreground">Awaiting filings</span>}
                </TableCell>
                <TableCell>{member.latest_quarter ?? member.quarter}</TableCell>
                <TableCell>
                  {reports[index] ? (
                    <TextLink href={`/companies/${member.ticker}/report`}>Read the report</TextLink>
                  ) : (
                    <span className="text-muted-foreground">Not written</span>
                  )}
                </TableCell>
              </TableRow>
            ))}
          </tbody>
        </Table>
      </Panel>
      {week && developments.length > 0 && (
        <Panel
          title={`Developments, week of ${formatDate(week)}`}
          actions={<TextLink href={`/briefings/${week}`}>Read the full briefing</TextLink>}
        >
          <ClaimList claims={developments} />
        </Panel>
      )}
      <Panel
        title="Industry developments"
        id="developments"
        note="A move counts as shared only when two thirds of at least three companies made it."
      >
        <Developments items={comparison.developments} />
      </Panel>
      <Panel title="Differences between companies" id="differences">
        {comparison.divergences.length > 0 ? (
          <Divergences items={comparison.divergences} />
        ) : (
          <p>
            {known.length < 2
              ? "A difference needs at least two companies with data."
              : "No two companies moved in opposite directions past a threshold."}
          </p>
        )}
      </Panel>
      <Panel title="Risks in the figures" id="risks">
        {risks.length > 0 ? (
          <Risks items={risks} />
        ) : (
          <p>No company shows figures that pull against each other.</p>
        )}
      </Panel>
      {lines.length > 0 && (
        <Panel
          title="Business lines"
          id="business"
          note="Each company defines its own segments, so these figures are not ranked against each other."
        >
          <BusinessLines items={lines} />
        </Panel>
      )}
      <Panel
        title="All measures"
        id="measures"
        note="Every figure links to its evidence. An asterisk marks a figure with limited comparability."
        actions={<TextLink href="/peers">Compare one measure</TextLink>}
      >
        <ComparisonTable comparison={comparison} />
      </Panel>
      <Panel
        title="Hypotheses"
        id="hypotheses"
        actions={<TextLink href="/hypotheses">See the evidence</TextLink>}
      >
        {hypotheses.length === 0 ? (
          <p>No hypothesis is being tracked.</p>
        ) : (
          <ul className="flex flex-col gap-3">
            {hypotheses.map((item) => (
              <li key={item.slug} className="grid gap-x-6 @2xl:grid-cols-[9rem_1fr]">
                <span className="text-sm font-medium first-letter:uppercase">{item.status}</span>
                <TextLink href={`/hypotheses#${item.slug}`}>{item.statement}</TextLink>
              </li>
            ))}
          </ul>
        )}
      </Panel>
      <Panel title="What cannot be compared" id="limits">
        <ComparisonLimits items={comparison.limitations} />
      </Panel>
    </>
  );
}
