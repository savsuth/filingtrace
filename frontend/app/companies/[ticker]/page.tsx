import type { Metadata } from "next";

import { MetricLineChart } from "@/components/charts/metric-line-chart";
import {
  EvidenceLink,
  PageHeader,
  PointValue,
  Tag,
  TextLink,
  ValidationTag,
  formatDate,
} from "@/components/page";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import { type Schemas, apiGetOr404 } from "@/lib/api/client";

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
  return (
    <Card size="sm" data-testid="metric" id={series.metric.key}>
      <CardHeader>
        <CardTitle>{series.metric.name}</CardTitle>
        <CardDescription className="font-mono text-xs">{series.metric.formula}</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-2">
        {series.points.some((point) => point.value !== null) && (
          <MetricLineChart metric={series.metric} points={series.points} />
        )}
        <details>
          <summary className="cursor-pointer text-sm text-muted-foreground">
            Values and evidence
          </summary>
          <Table>
            <tbody>
              {series.points.toReversed().map((point) => (
                <TableRow key={point.evidence_id}>
                  <TableCell>{point.quarter}</TableCell>
                  <TableCell>
                    <PointValue point={point} />
                  </TableCell>
                  <TableCell className="text-xs text-muted-foreground">{point.reason}</TableCell>
                </TableRow>
              ))}
            </tbody>
          </Table>
        </details>
      </CardContent>
    </Card>
  );
}

/** Growth by segment, one report at a time: both years are the same filing's own figures. */
function Segments({ reports }: { reports: Schemas["SegmentReport"][] }) {
  if (reports.length === 0) return null;
  return (
    <section className="flex flex-col gap-3" data-testid="segments">
      <h2 className="text-lg font-semibold">Revenue by segment</h2>
      {reports.map((report, index) => (
        <details key={report.filing.evidence_id} open={index === 0}>
          <summary className="cursor-pointer text-sm">
            {report.filing.form}, {formatDate(report.period_start)} to{" "}
            {formatDate(report.period_end)} <EvidenceLink id={report.filing.evidence_id} />
          </summary>
          {report.withheld ? (
            <p className="text-sm">
              <Tag>withheld</Tag> {report.withheld}
            </p>
          ) : (
            <Table>
              <thead>
                <TableRow>
                  <TableHead>Segment</TableHead>
                  <TableHead>Revenue</TableHead>
                  <TableHead>Growth on the year before</TableHead>
                  <TableHead>Evidence</TableHead>
                </TableRow>
              </thead>
              <tbody>
                {report.segments.map((segment) => (
                  <TableRow key={segment.segment}>
                    <TableCell>{segment.segment}</TableCell>
                    <TableCell className="tabular-nums">{segment.shown_revenue}</TableCell>
                    <TableCell className="tabular-nums">{segment.shown_growth ?? "none"}</TableCell>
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
    </section>
  );
}

function Validation({ report }: { report: Schemas["ValidationReport"] }) {
  const checked = report.figures.filter((figure) => figure.status !== "unsupported");
  const validated = checked.filter((figure) => figure.status === "validated").length;
  return (
    <section className="flex flex-col gap-3" id="validation" data-testid="validation">
      <h2 className="text-lg font-semibold">Validation</h2>
      {report.figures.length === 0 ? (
        <p>No figure was ever checked against a printed statement. Treat all as provisional.</p>
      ) : (
        <details>
          <summary className="cursor-pointer">
            {validated} of {checked.length} figures are validated against printed statements of real
            filings.
          </summary>
          <Table>
            <tbody>
              {report.figures.map((figure) => (
                <TableRow key={figure.figure}>
                  <TableCell>{figure.figure.replaceAll("_", " ")}</TableCell>
                  <TableCell>
                    <ValidationTag validation={figure} />
                  </TableCell>
                  <TableCell className="text-xs whitespace-normal text-muted-foreground">
                    {figure.reason}
                  </TableCell>
                </TableRow>
              ))}
            </tbody>
          </Table>
        </details>
      )}
    </section>
  );
}

export default async function Company({ params }: Props) {
  const { ticker } = await params;
  const [company, metrics, segments, validation] = await Promise.all([
    apiGetOr404("/api/v1/companies/{ticker}", { path: { ticker } }),
    apiGetOr404("/api/v1/companies/{ticker}/metrics", { path: { ticker } }),
    apiGetOr404("/api/v1/companies/{ticker}/segments", { path: { ticker } }),
    apiGetOr404("/api/v1/companies/{ticker}/validation", { path: { ticker } }),
  ]);
  return (
    <>
      <PageHeader title={`${company.name}, ${company.ticker}`}>
        CIK {company.cik}. Latest quarter: {company.latest_quarter ?? "no data"}. Peer groups:{" "}
        {company.peer_groups.map((group, index) => (
          <span key={group}>
            {index > 0 && ", "}
            <TextLink href={`/peers?group=${group}`}>{group.replaceAll("_", " ")}</TextLink>
          </span>
        ))}
      </PageHeader>
      {metrics.length === 0 && <p>No metric has been calculated: no filing is stored.</p>}
      {CATEGORIES.map(([key, title]) => {
        const chosen = metrics.filter((series) => series.metric.category === key);
        if (chosen.length === 0) return null;
        return (
          <section key={key} className="flex flex-col gap-3">
            <h2 className="text-lg font-semibold">{title}</h2>
            <div className="grid items-start gap-4 md:grid-cols-2">
              {chosen.map((series) => (
                <Series key={series.metric.key} series={series} />
              ))}
            </div>
          </section>
        );
      })}
      <Segments reports={segments} />
      <Validation report={validation} />
      <section className="flex flex-col gap-3">
        <h2 className="text-lg font-semibold">Filings</h2>
        {company.filing_list.length === 0 ? (
          <p>No filings collected.</p>
        ) : (
          <Table>
            <thead>
              <TableRow>
                <TableHead>Form</TableHead>
                <TableHead>Period end</TableHead>
                <TableHead>Accepted</TableHead>
                <TableHead>Read</TableHead>
                <TableHead>Evidence</TableHead>
              </TableRow>
            </thead>
            <tbody>
              {company.filing_list.map((filing) => (
                <TableRow key={filing.evidence_id}>
                  <TableCell>{filing.form}</TableCell>
                  <TableCell>{filing.period_end ? formatDate(filing.period_end) : ""}</TableCell>
                  <TableCell>{formatDate(filing.accepted_at)}</TableCell>
                  <TableCell>{filing.extraction}</TableCell>
                  <TableCell>
                    <EvidenceLink id={filing.evidence_id} />
                  </TableCell>
                </TableRow>
              ))}
            </tbody>
          </Table>
        )}
      </section>
    </>
  );
}
