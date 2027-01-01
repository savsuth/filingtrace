import { ArrowRight } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";

import { MetricLineChart } from "@/components/charts/metric-line-chart";
import { Risks, risksOf } from "@/components/comparison";
import { FinancialCharts, FinancialHistory, Snapshot } from "@/components/financials";
import { SectionNav } from "@/components/nav";
import {
  CHECKS,
  EXTRACTION,
  EvidenceLink,
  Fold,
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
  reasonInWords,
  shortAmount,
  stateLabel,
  withSign,
} from "@/components/page";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import { type Schemas, apiGet, apiGetOr404, apiGetOrNull } from "@/lib/api/client";
import { FIGURES, MEASURES, MEASURE_GROUPS } from "@/lib/glossary";
import { cn } from "@/lib/utils";

type Props = PageProps<"/companies/[ticker]">;

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  return { title: (await params).ticker.toUpperCase() };
}

function Series({ series }: { series: Schemas["MetricSeries"] }) {
  const latest = series.points.at(-1);
  const newest = series.points.toReversed();
  const valued = series.points.filter((point) => point.value !== null);
  const missing = Map.groupBy(
    newest.filter((point) => point.shown === null),
    (point) => (point.reason ? reasonInWords(point.reason) : stateLabel(point.state)),
  );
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
      {MEASURES[series.metric.key] && (
        <p className="text-sm text-muted-foreground">{MEASURES[series.metric.key]}</p>
      )}
      {valued.length > 1 ? (
        <MetricLineChart
          metric={series.metric}
          points={series.points.map((point) => ({ ...point, shown: point.shown ?? stateLabel(point.state) }))}
        />
      ) : (
        <p data-testid="no-chart" className="rounded-lg bg-muted px-4 py-3 text-sm">
          {valued.length === 1
            ? `Only ${valued[0].quarter} has a value. A chart requires at least two quarters.`
            : `No value is available. ${latest?.reason ? reasonInWords(latest.reason) : ""}`}
        </p>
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
            {newest.filter((point) => point.shown !== null).map((point) => (
              <TableRow key={point.evidence_id}>
                <TableCell className="pl-0 whitespace-nowrap">{point.quarter}</TableCell>
                <TableCell className="whitespace-nowrap">
                  <PointValue point={point} />
                </TableCell>
                <TableCell className="text-xs text-muted-foreground">
                  {point.reason && reasonInWords(point.reason)}
                </TableCell>
              </TableRow>
            ))}
          </tbody>
        </Table>
        {missing.size > 0 && (
          <div data-testid="missing" className="flex flex-col gap-1.5 pt-3 text-xs text-muted-foreground">
            <p className="font-medium">Not available</p>
            {[...missing].map(([reason, points]) => (
              <p key={reason}>
                {points.map((point, index) => (
                  <span key={point.evidence_id}>
                    {index > 0 && ", "}
                    <TextLink href={`/evidence/${point.evidence_id}`}>{point.quarter}</TextLink>
                  </span>
                ))}
                . {reason}
              </p>
            ))}
          </div>
        )}
      </details>
    </div>
  );
}

function SegmentTable({ report }: { report: Schemas["SegmentReport"] }) {
  return (
    <Table>
      <thead>
        <TableRow>
          <TableHead className="pl-0">Segment</TableHead>
          <TableHead>Revenue</TableHead>
          <TableHead>Growth, year over year</TableHead>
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
            <TableCell className="tabular-nums">{segment.shown_growth ? withSign(segment.shown_growth) : "\u2013"}</TableCell>
            <TableCell className="tabular-nums">{segment.shown_operating_income ?? "\u2013"}</TableCell>
            <TableCell className="tabular-nums">{segment.shown_margin ?? "\u2013"}</TableCell>
            <TableCell className="flex gap-1">
              {segment.evidence.map((id) => (
                <EvidenceLink key={id} id={id} />
              ))}
            </TableCell>
          </TableRow>
        ))}
      </tbody>
    </Table>
  );
}

function SegmentPeriod({ report }: { report: Schemas["SegmentReport"] }) {
  return (
    <>
      {report.filing.form}, {formatDate(report.period_start)} to {formatDate(report.period_end)}{" "}
      <EvidenceLink id={report.filing.evidence_id} />
    </>
  );
}

/** Growth by segment, one report at a time: both years are the same filing's own figures. */
function Segments({ reports }: { reports: Schemas["SegmentReport"][] }) {
  const [latest, ...earlier] = reports;
  if (!latest) return null;
  const withheld = Map.groupBy(
    earlier.filter((report) => report.withheld),
    (report) => report.withheld,
  );
  return (
    <Panel
      title="Segments"
      id="segments"
      data-testid="segments"
      note="Business segments as defined by the company. A dash indicates that the filing does not report the figure."
    >
      <p className="text-sm">
        <SegmentPeriod report={latest} />
      </p>
      {latest.withheld ? <Withheld reason={latest.withheld} /> : <SegmentTable report={latest} />}
      {earlier.length > 0 && (
        <Fold label={`Earlier reports (${earlier.length})`}>
          <div className="flex flex-col gap-4">
            {earlier
              .filter((report) => !report.withheld)
              .map((report) => (
                <details key={report.filing.evidence_id}>
                  <summary className="cursor-pointer pb-3 text-sm">
                    <SegmentPeriod report={report} />
                  </summary>
                  <SegmentTable report={report} />
                </details>
              ))}
            {[...withheld].map(([reason, found]) => (
              <div key={reason} className="flex flex-col gap-1.5">
                <Withheld reason={reason!} />
                <ul className="flex flex-col gap-1.5 text-sm text-muted-foreground">
                  {found.map((report) => (
                    <li key={report.filing.evidence_id}>
                      <SegmentPeriod report={report} />
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        </Fold>
      )}
    </Panel>
  );
}

function Withheld({ reason }: { reason: string }) {
  return (
    <p className="text-sm">
      <Tag>Not shown</Tag> <span className="inline-block first-letter:uppercase">{reason}.</span>
    </p>
  );
}

function Validation({ report, names }: { report: Schemas["ValidationReport"]; names: Map<string, string> }) {
  const checked = report.figures.filter((figure) => figure.applies);
  const counts = Object.entries(CHECKS)
    .map(([key, name]) => [name, checked.filter((figure) => figure.check === key).length] as const)
    .filter(([, count]) => count > 0);
  // One row for all figures with the same result and the same explanation.
  const results = Map.groupBy(report.figures, (figure) =>
    [figure.applies, figure.check, figure.compared === 0 || !figure.applies ? figure.reason : ""].join("/"),
  );
  return (
    <Panel title="Verification of figures"
      note="Recorded figures are compared with the financial statements printed in the filings." id="validation" data-testid="validation">
      {report.figures.length === 0 ? (
        <p>No figure has been compared with a printed statement.</p>
      ) : (
        <details>
          <summary className="cursor-pointer pb-3">
            {checked.length} figures.{" "}
            {counts.map(([name, count]) => `${name}: ${count}`).join(". ")}.
          </summary>
          <Table>
            <tbody>
              {[...results].map(([key, found]) => (
                <TableRow key={key}>
                  <TableCell className="pl-0">
                    <ValidationTag validation={found[0]} />
                  </TableCell>
                  <TableCell className="whitespace-normal">
                    <ul className="flex flex-col gap-1">
                      {found.map((figure) => (
                        <li key={figure.figure}>
                          {names.get(figure.figure) ?? FIGURES[figure.figure]?.[0] ?? nameInWords(figure.figure.replaceAll("_", " "))}
                          {figure.applies && figure.compared > 0 && (
                            <span className="text-muted-foreground">: {validationReason(figure)}</span>
                          )}
                        </li>
                      ))}
                    </ul>
                    {(found[0].compared === 0 || !found[0].applies) && (
                      <p className="pt-1 text-xs text-muted-foreground">{validationReason(found[0])}</p>
                    )}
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
  const shown = MEASURE_GROUPS.filter(([key]) => metrics.some((s) => s.metric.category === key));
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
              View report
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
          : "Not covered: no filings are on record for this company"}
        {company.peer_groups.length > 0 && ". Peer groups:  "}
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
              ["validation", "Checks"],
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
        <Panel title="Potential risks" id="risks" note="Adverse combinations of measures in the most recent quarter.">
          <Risks items={risks} />
        </Panel>
      )}
      <Segments reports={segments} />
      {company.filing_list.length > 0 && (
        <Validation
          report={validation}
          names={new Map(metrics.map(({ metric }) => [metric.key, metric.name]))}
        />
      )}
      <Panel title="Filings" id="filings">
        {company.filing_list.length === 0 ? (
          <p>No filings have been collected, and no figures are available.</p>
        ) : (
          <Table>
            <thead>
              <TableRow className="hover:bg-transparent">
                <TableHead className="pl-0">Form</TableHead>
                <TableHead>Period ended</TableHead>
                <TableHead>Filed</TableHead>
                <TableHead>Figures read</TableHead>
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
                    {EXTRACTION[filing.extraction]}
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
