import { ArrowRight } from "lucide-react";
import Link from "next/link";

import { QuarterBarChart } from "@/components/charts/quarter-bar-chart";
import { Developments, withData } from "@/components/comparison";
import { statusInWords } from "@/components/hypothesis";
import { ClaimList, PageHeader, Panel, Tag, TextLink, formatDate, groupInWords, monthsOf, shortAmount } from "@/components/page";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import { type Schemas, apiGet, apiGetOrNull } from "@/lib/api/client";

async function LatestBriefing({ week }: { week: string }) {
  const briefing = await apiGet("/api/v1/briefings/{week}", { path: { week } });
  return (
    <Panel
      title="Executive summary"
      actions={<TextLink href={`/briefings/${week}`}>Read the full briefing</TextLink>}
    >
      <ClaimList claims={briefing.sections[0].claims} />
    </Panel>
  );
}

/** The company that filed last, by its revenue. */
async function LatestFiler({ company }: { company: Schemas["Company"] }) {
  const { ticker } = company;
  const figures = await apiGet("/api/v1/companies/{ticker}/figures", { path: { ticker } });
  const revenue = figures.find((series) => series.key === "revenue");
  const latest = revenue?.points.at(-1);
  return (
    <Panel title="Latest filer">
      <div className="flex flex-1 flex-col gap-5">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="type-wide text-2xl font-semibold">{company.name}</p>
            <p className="text-sm text-muted-foreground">
              Filed {formatDate(company.latest_filing!)} for {company.latest_quarter}
            </p>
          </div>
          {latest && (
            <p className="text-right">
              <Link
                href={`/evidence/${latest.evidence_id}`}
                className="type-wide text-2xl font-semibold decoration-1 underline-offset-4 hover:underline"
              >
                {shortAmount(latest.shown)}
              </Link>
              <span className="block text-sm text-muted-foreground">revenue</span>
            </p>
          )}
        </div>
        {revenue && (
          <QuarterBarChart name="Revenue" points={revenue.points} className="min-h-52 flex-1" />
        )}
        <Link
          href={`/companies/${ticker}`}
          className="group flex items-center justify-between rounded-lg bg-primary px-4 py-3 font-medium text-primary-foreground transition-colors hover:bg-primary/90"
        >
          View {company.name}
          <ArrowRight
            aria-hidden
            className="size-4 transition-transform duration-200 group-hover:translate-x-1"
          />
        </Link>
      </div>
    </Panel>
  );
}

export default async function Overview() {
  const [status, companies, comparison, hypotheses] = await Promise.all([
    apiGet("/api/v1/status"),
    apiGet("/api/v1/companies"),
    apiGet("/api/v1/comparison"),
    apiGet("/api/v1/hypotheses"),
  ]);
  const known = comparison ? withData(comparison).length : 0;
  const developments = comparison?.developments.filter((d) => ["shared", "opposite"].includes(d.verdict)) ?? [];
  const open = hypotheses.filter((h) => !["confirmed", "rejected", "inconclusive"].includes(h.status));
  const covered = companies.filter((company) => company.latest_quarter);
  const latest = covered
    .filter((company) => company.latest_filing)
    .toSorted((a, b) => b.latest_filing!.localeCompare(a.latest_filing!))[0];
  const written = await Promise.all(
    covered.map(({ ticker }) => apiGetOrNull("/api/v1/companies/{ticker}/report", { path: { ticker } })),
  );
  const reports = new Set(covered.filter((_, index) => written[index]).map(({ ticker }) => ticker));
  const week = status.latest_briefing_week;
  return (
    <>
      <PageHeader title={week ? `Week of ${formatDate(week)}` : "Overview"}>
        <span className="mb-2 block">
          Analysis of quarterly and annual SEC filings, with comparisons over time and against peers. Each figure
          is linked to its source filing. Definitions are provided in the{" "}
          <TextLink href="/guide">guide</TextLink>.
        </span>
        <span data-testid="data-status">
          {status.companies_with_data} {status.companies_with_data === 1 ? "company" : "companies"}{" "}
          covered, from {status.filings} {status.filings === 1 ? "filing" : "filings"}.
        </span>
      </PageHeader>
      <div className="grid gap-6 lg:grid-cols-[1.15fr_1fr]">
        {week ? (
          <LatestBriefing week={week} />
        ) : (
          <Panel title="Executive summary">
            <p>No briefing has been published yet.</p>
          </Panel>
        )}
        {latest && <LatestFiler company={latest} />}
      </div>
      {comparison && known > 0 && (
        <div className="grid items-start gap-6 lg:grid-cols-[1.15fr_1fr]">
          <Panel
            title="Across the companies"
            note={
              comparison.calendar_quarter
                ? `${monthsOf(comparison.calendar_quarter)}, the latest period reported by most companies.`
                : undefined
            }
            actions={<TextLink href="/intelligence">View all findings</TextLink>}
          >
            {developments.length > 0 ? (
              <Developments items={developments} />
            ) : (
              <p>
                {known} of {comparison.members.length} core companies {known === 1 ? "has" : "have"}{" "}
                data. {known < 3 ? "At least three are required to identify a shared trend." : "No shared trend was identified for this quarter."}
              </p>
            )}
          </Panel>
          <Panel
            title="Open hypotheses"
            note="Predictions to be tested against upcoming filings."
            actions={<TextLink href="/hypotheses">View evidence</TextLink>}
          >
            {open.length === 0 ? (
              <p>No open hypothesis is being tracked.</p>
            ) : (
              <ul className="flex flex-col gap-4 text-sm">
                {open.map((item) => (
                  <li key={item.slug} className="flex flex-col gap-0.5">
                    <TextLink href={`/hypotheses#${item.slug}`}>{item.statement}</TextLink>
                    <span className="text-muted-foreground">
                      {statusInWords(item.status)}
                      {item.confidence && `, ${item.confidence} confidence`}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </Panel>
        </div>
      )}
      <Panel title="Companies" id="companies">
        {covered.length === 0 && <p>No company figures are available.</p>}
        {covered.length > 0 && (
          <Table>
            <thead>
              <TableRow className="hover:bg-transparent">
                <TableHead className="pl-0">Company</TableHead>
                <TableHead>Ticker</TableHead>
                <TableHead>Latest quarter</TableHead>
                <TableHead>Latest filing</TableHead>
                <TableHead>Report</TableHead>
                <TableHead>Peer groups</TableHead>
              </TableRow>
            </thead>
            <tbody>
              {covered.map((company) => (
                <TableRow key={company.ticker}>
                  <TableCell className="pl-0 font-medium">
                    <TextLink href={`/companies/${company.ticker}`}>{company.name}</TextLink>
                  </TableCell>
                  <TableCell>{company.ticker}</TableCell>
                  <TableCell>{company.latest_quarter}</TableCell>
                  <TableCell>
                    {company.latest_filing && formatDate(company.latest_filing)}
                  </TableCell>
                  <TableCell>
                    {reports.has(company.ticker) ? (
                      <TextLink href={`/companies/${company.ticker}/report`}>Read</TextLink>
                    ) : (
                      <span className="text-muted-foreground">Not written</span>
                    )}
                  </TableCell>
                  <TableCell>
                    <span className="flex flex-wrap gap-1">
                      {company.peer_groups.map((group) => (
                        <Tag key={group}>{groupInWords(group)}</Tag>
                      ))}
                    </span>
                  </TableCell>
                </TableRow>
              ))}
            </tbody>
          </Table>
        )}
      </Panel>
    </>
  );
}
