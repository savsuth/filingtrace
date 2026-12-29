import { ArrowRight } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";

import { MetricLineChart } from "@/components/charts/metric-line-chart";
import { Risks, risksOf } from "@/components/comparison";
import { FinancialCharts, FinancialHistory, Snapshot } from "@/components/financials";
import { SectionNav } from "@/components/nav";
import {
  CHECKS,
  EvidenceLink,
  PageHeader,
  Panel,
  PointValue,
  Tag,
  TextLink,
  ValidationTag,
  validationReason,
  formatDate,
  formulaInWords,
  groupInWords,
  nameInWords,
  shortAmount,
} from "@/components/page";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import { type Schemas, apiGet, apiGetOr404, apiGetOrNull } from "@/lib/api/client";
import { cn } from "@/lib/utils";

type Props = PageProps<"/companies/[ticker]">;

const CATEGORIES: [string, string][] = [
  ["growth", "Growth"],
  ["margin", "Margins"],
  ["cash_flow", "Cash flow"],
  ["investment", "Investment"],
  ["balance_sheet", "Balance sheet"],
];

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  return { title: (await params).ticker.toUpperCase() };
}

function Series({ series }: { series: Schemas["MetricSeries"] }) {
  const latest = series.points.at(-1);
  return (
    <div data-testid="metric" id={series.metric.key} className="flex flex-col gap-3">
      <div className="flex items-start justify-between gap-3 @2xl:min-h-11">
        <h3 className="text-sm font-semibold">{series.metric.name}</h3>
        {latest?.shown && (
          <p className="shrink-0 text-right text-lg leading-tight font-semibold">
            <PointValue point={{ ...latest, shown: shortAmount(latest.shown) }} />
          </p>
        )}
      </div>
      {series.points.some((point) => point.value !== null) && (
        <MetricLineChart metric={series.metric} points={series.points} />
      )}
      <details className="text-sm">
        <summary className="cursor-pointer text-muted-foreground transition-colors hover:text-foreground">
          Values and evidence
        </summary>
        <p className="py-3 text-muted-foreground">
          Formula: <span className="text-foreground">{formulaInWords(series.metric.formula)}</span>
        </p>
        <Table>
          <tbody>
            {series.points.toReversed().map((point) => (
              <TableRow key={point.evidence_id}>
                <TableCell className="pl-0 whitespace-nowrap">{point.quarter}</TableCell>
                <TableCell className="whitespace-nowrap">
                  <PointValue point={point} />
                </TableCell>
                <TableCell className="text-xs text-muted-foreground">
                  {point.reason && formulaInWords(point.reason)}
                </TableCell>
              </TableRow>
            ))}
          </tbody>
        </Table>
      </details>
    </div>
  );
}

/** Growth by segment, one report at a time: both years are the same filing's own figures. */
function Segments({ reports }: { reports: Schemas["SegmentReport"][] }) {
  if (reports.length === 0) return null;
  return (
    <Panel title="Segments" id="segments" data-testid="segments">
      {reports.map((report, index) => (
        <details key={report.filing.evidence_id} open={index === 0}>
          <summary className="cursor-pointer pb-3 text-sm">
            {report.filing.form}, {formatDate(report.period_start)} to{" "}
            {formatDate(report.period_end)}{" "}
            <EvidenceLink id={report.filing.evidence_id} />
          </summary>
          {report.withheld ? (
            <p className="text-sm">
              <Tag>Withheld</Tag>{" "}
              <span className="inline-block first-letter:uppercase">{report.withheld}.</span>
            </p>
          ) : (
            <Table>
              <thead>
                <TableRow>
                  <TableHead className="pl-0">Segment</TableHead>
                  <TableHead>Revenue</TableHead>
                  <TableHead>Year over year</TableHead>
                  <TableHead>Operating income</TableHead>
                  <TableHead>Operating margin</TableHead>
                  <TableHead>Evidence</TableHead>
                </TableRow>
              </thead>
              <tbody>
                {report.segments.map((segment) => (
                  <TableRow key={segment.segment}>
                    <TableCell className="pl-0">{segment.name}</TableCell>
                    <TableCell className="tabular-nums">{segment.shown_revenue}</TableCell>
                    <TableCell className="tabular-nums">{segment.shown_growth ?? "Not available"}</TableCell>
                    <TableCell className="tabular-nums">{segment.shown_operating_income ?? "Not reported"}</TableCell>
                    <TableCell className="tabular-nums">{segment.shown_margin ?? "Not reported"}</TableCell>
                    <TableCell className="flex gap-1">
                      {segment.evidence.map((id) => (
                        <EvidenceLink key={id} id={id} />
                      ))}
                    </TableCell>
                  </TableRow>
                ))}
              </tbody>
            </Table>
          )}
        </details>
      ))}
    </Panel>
  );
}

function Validation({ report }: { report: Schemas["ValidationReport"] }) {
  const checked = report.figures.filter((figure) => figure.applies);
  const counts = Object.entries(CHECKS)
    .map(([key, name]) => [name, checked.filter((figure) => figure.check === key).length] as const)
    .filter(([, count]) => count > 0);
  return (
    <Panel title="Comparison with filings" id="validation" data-testid="validation">
      {report.figures.length === 0 ? (
        <p>No figures have been compared with printed statements yet.</p>
      ) : (
        <details>
          <summary className="cursor-pointer pb-3">
            {checked.length} figures.{" "}
            {counts.map(([name, count]) => `${name}: ${count}`).join(". ")}.
          </summary>
          <Table>
            <tbody>
              {report.figures.map((figure) => (
                <TableRow key={figure.figure}>
                  <TableCell className="pl-0">
                    {nameInWords(figure.figure.replaceAll("_", " "))}
                  </TableCell>
                  <TableCell>
                    <ValidationTag validation={figure} />
                  </TableCell>
                  <TableCell className="text-xs whitespace-normal text-muted-foreground">
                    {validationReason(figure)}
                  </TableCell>
                </TableRow>
              ))}
            </tbody>
          </Table>
        </details>
      )}
    </Panel>
  );
}

export default async function Company({ params }: Props) {
  const { ticker } = await params;
  const [company, metrics, segments, validation, figures, written, comparison] = await Promise.all([
    apiGetOr404("/api/v1/companies/{ticker}", { path: { ticker } }),
    apiGetOr404("/api/v1/companies/{ticker}/metrics", { path: { ticker } }),
    apiGetOr404("/api/v1/companies/{ticker}/segments", { path: { ticker } }),
    apiGetOr404("/api/v1/companies/{ticker}/validation", { path: { ticker } }),
    apiGetOr404("/api/v1/companies/{ticker}/figures", { path: { ticker } }),
    apiGetOrNull("/api/v1/companies/{ticker}/report", { path: { ticker } }),
    apiGet("/api/v1/comparison"),
  ]);
  const shown = CATEGORIES.filter(([key]) => metrics.some((s) => s.metric.category === key));
  const revenue = figures.find((series) => series.key === "revenue")?.points ?? [];
  const risks = comparison ? risksOf(comparison, company.ticker) : [];
  return (
    <>
      <PageHeader
        title={
          <>
            {company.name}{" "}
            <span className="font-normal text-ink-muted">{company.ticker}</span>
          </>
        }
        engraving={revenue.length > 1 ? revenue.map((point) => Number(point.value)) : undefined}
        actions={
          written && (
            <Link
              href={`/companies/${company.ticker}/report`}
              className="group flex items-center gap-2 rounded-lg bg-ink-foreground px-4 py-2.5 font-medium text-ink transition-colors hover:bg-ink-muted"
            >
              Read the report
              <ArrowRight
                aria-hidden
                className="size-4 transition-transform duration-200 group-hover:translate-x-1"
              />
            </Link>
          )
        }
        belowIsWide
        below={<Snapshot figures={figures} metrics={metrics} />}
      >
        {company.latest_quarter
          ? `Latest quarter: ${company.latest_quarter}`
          : "Not covered: no filing of this company is stored"}
        {company.peer_groups.length > 0 && ". Peers: "}
        {company.peer_groups.map((group, index) => (
          <span key={group}>
            {index > 0 && ", "}
            <TextLink href={`/peers?group=${group}`}>{groupInWords(group)}</TextLink>
          </span>
        ))}
      </PageHeader>
      {figures.length > 0 && (
        <div className="bleed page-grid sticky top-0 z-10 -mt-6 border-b bg-card">
          <SectionNav
            label="On this page"
            sections={[
              ["performance", "Revenue and profit"],
              ["history", "Quarterly history"],
              ...shown,
              ...(risks.length > 0 ? ([["risks", "Risks"]] as [string, string][]) : []),
              ...(segments.length > 0 ? ([["segments", "Segments"]] as [string, string][]) : []),
              ["validation", "Comparison"],
              ["filings", "Filings"],
            ]}
          />
        </div>
      )}
      <FinancialCharts figures={figures} />
      <FinancialHistory figures={figures} />
      {shown.map(([key, title]) => {
        const chosen = metrics.filter((series) => series.metric.category === key);
        return (
          <Panel key={key} id={key} title={title}>
            <div
              className={cn(
                "grid items-start gap-x-10 gap-y-9 @2xl:grid-cols-2",
                chosen.length === 4 ? "@5xl:grid-cols-4" : "@5xl:grid-cols-3",
              )}
            >
              {chosen.map((series) => (
                <Series key={series.metric.key} series={series} />
              ))}
            </div>
          </Panel>
        );
      })}
      {risks.length > 0 && (
        <Panel title="Risks in the figures" id="risks">
          <Risks items={risks} />
        </Panel>
      )}
      <Segments reports={segments} />
      {company.filing_list.length > 0 && <Validation report={validation} />}
      <Panel title="Filings" id="filings">
        {company.filing_list.length === 0 ? (
          <p>No filings have been collected, so there are no figures to show.</p>
        ) : (
          <Table>
            <thead>
              <TableRow className="hover:bg-transparent">
                <TableHead className="pl-0">Form</TableHead>
                <TableHead>Period end</TableHead>
                <TableHead>Accepted by SEC</TableHead>
                <TableHead>Data extraction</TableHead>
                <TableHead>Evidence</TableHead>
              </TableRow>
            </thead>
            <tbody>
              {company.filing_list.map((filing) => (
                <TableRow key={filing.evidence_id}>
                  <TableCell className="pl-0 font-medium">{filing.form}</TableCell>
                  <TableCell>{filing.period_end ? formatDate(filing.period_end) : ""}</TableCell>
                  <TableCell>{formatDate(filing.accepted_at)}</TableCell>
                  <TableCell>
                    <span className="inline-block first-letter:uppercase">{filing.extraction}</span>
                  </TableCell>
                  <TableCell>
                    <EvidenceLink id={filing.evidence_id} />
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
