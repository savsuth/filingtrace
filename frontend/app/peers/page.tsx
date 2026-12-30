import type { Metadata } from "next";

import { BusinessLines, ComparisonLimits, ComparisonTable, withData } from "@/components/comparison";
import { PeerBarChart } from "@/components/charts/peer-bar-chart";
import { SectionNav } from "@/components/nav";
import {
  PageHeader,
  Panel,
  PointValue,
  TextLink,
  formulaInWords,
  monthsInShort,
  monthsOf,
  reasonInWords,
} from "@/components/page";
import { Button } from "@/components/ui/button";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import { apiGet, apiGetOr404 } from "@/lib/api/client";
import { MEASURES } from "@/lib/glossary";

export const metadata: Metadata = { title: "Peers" };

function first(value: string | string[] | undefined) {
  return Array.isArray(value) ? value[0] : value;
}

function Choice({
  label,
  name,
  value,
  options,
}: {
  label: string;
  name: string;
  value: string;
  options: [string, string][];
}) {
  return (
    <label className="flex min-w-0 flex-col gap-1.5 text-sm font-medium">
      {label}
      <select name={name} defaultValue={value} className="h-10 max-w-full rounded-lg border border-input bg-card px-3 font-normal transition-colors hover:border-ring">
        {options.map(([key, text]) => (
          <option key={key} value={key}>
            {text}
          </option>
        ))}
      </select>
    </label>
  );
}

export default async function Peers({ searchParams }: PageProps<"/peers">) {
  const query = await searchParams;
  const [groups, metrics] = await Promise.all([
    apiGet("/api/v1/peer-groups"),
    apiGet("/api/v1/metrics"),
  ]);
  if (groups.length === 0 || metrics.length === 0) {
    return (
      <>
        <PageHeader title="Peers" />
        <Panel>
          <p>No comparison is available. Figures are shown after a filing has been processed.</p>
        </Panel>
      </>
    );
  }
  const slug = first(query.group) ?? groups[0].slug;
  const metric = first(query.metric) ?? metrics[0].key;
  const asked = first(query.quarter);
  const quarter = asked && /^\d{4}Q[1-4]$/.test(asked) ? asked : undefined;
  const [comparison, core] = await Promise.all([
    apiGetOr404("/api/v1/peer-groups/{slug}/compare", {
      path: { slug },
      query: { metric, quarter },
    }),
    apiGet("/api/v1/comparison"),
  ]);
  const limits = comparison.rows.filter((row) => row.limit);
  const known = comparison.rows.filter((row) => row.point?.value);
  const all = core && withData(core).length > 0 ? core : null;
  const lines = all?.specific.filter((company) => company.lines.length > 0) ?? [];
  const names = new Map(comparison.rows.map((row) => [row.ticker, row.name]));
  return (
    <>
      <PageHeader title="Peers">
        Comparison of financial measures across companies, by individual measure or in full.
      </PageHeader>
      {all && (
        <div className="bleed page-grid sticky top-0 z-10 -mt-6 border-b bg-card">
          <SectionNav
            label="On this page"
            sections={[
              ["one", "One measure"],
              ["measures", "All measures"],
              ...(lines.length > 0 ? ([["business", "Business lines"]] as [string, string][]) : []),
              ["limits", "Limits"],
            ]}
          />
        </div>
      )}
      <Panel
        id="one"
        title={
          comparison.metric.name +
          (comparison.calendar_quarter
            ? `, ${monthsOf(comparison.calendar_quarter)}`
            : "")
        }
        note={`${MEASURES[metric] ? `${MEASURES[metric]} ` : ""}Formula: ${formulaInWords(comparison.metric.formula)}.`}
      >
        <form className="flex flex-wrap items-end gap-3" key={`${slug}/${metric}`}>
          <Choice
            label="Group"
            name="group"
            value={slug}
            options={groups.map((g) => [g.slug, g.name])}
          />
          <Choice
            label="Measure"
            name="metric"
            value={metric}
            options={metrics.map((m) => [m.key, m.name])}
          />
          <Button type="submit" className="h-10 px-5">
            Compare
          </Button>
        </form>
        {comparison.group.description && (
          <p className="max-w-[75ch] text-sm text-muted-foreground">{comparison.group.description}</p>
        )}
        {quarter && (
          <p className="text-sm text-muted-foreground">
            An earlier quarter is shown.{" "}
            <TextLink href={`/peers?group=${slug}&metric=${metric}`}>View the latest quarter</TextLink>
          </p>
        )}
        {known.length > 1 && <PeerBarChart comparison={comparison} />}
        {known.length === 1 && (
          <p className="rounded-lg bg-muted px-4 py-3 text-sm">
            Only {known[0].name} has reported this measure. At least two companies are required for a comparison.
          </p>
        )}
        <Table>
          <thead>
            <TableRow className="hover:bg-transparent">
              <TableHead className="pl-0">Company</TableHead>
              <TableHead>Fiscal quarter</TableHead>
              <TableHead className="text-right">{comparison.metric.name}</TableHead>
            </TableRow>
          </thead>
          <tbody>
            {comparison.rows.map((row) => (
              <TableRow key={row.ticker}>
                <TableCell className="pl-0 font-medium">
                  <TextLink href={`/companies/${row.ticker}`}>{row.name}</TextLink>
                </TableCell>
                <TableCell>{row.point?.quarter}</TableCell>
                <TableCell className="text-right">
                  <PointValue point={row.point} />
                  {row.limit && row.point?.value && <sup aria-label="limited comparability">*</sup>}
                  {row.point?.reason && (
                    <p className="text-xs text-muted-foreground">
                      {reasonInWords(row.point.reason)}
                    </p>
                  )}
                </TableCell>
              </TableRow>
            ))}
          </tbody>
        </Table>
        {limits.length > 0 && (
          <div className="text-sm">
            <h3 className="font-semibold">Limited comparability</h3>
            <ul className="flex max-w-[80ch] list-disc flex-col gap-1 pt-1.5 pl-5">
              {limits.map((row) => (
                <li key={row.ticker}>
                  {row.name}: {row.limit}
                  {!row.ranked && " Left out of the chart and the median."}
                </li>
              ))}
            </ul>
          </div>
        )}
      </Panel>
      {known.length > 0 && comparison.history_quarters.length > 1 && (
        <Panel title={`${comparison.metric.name} : quarterly history`} note="Each column shows the fiscal quarter closest to the calendar period. A dash indicates that no value is on record.">
          <Table data-testid="peer-history">
            <thead>
              <TableRow className="hover:bg-transparent">
                <TableHead className="pl-0">Company</TableHead>
                {comparison.history_quarters.map((name) => (
                  <TableHead key={name} className="text-right">
                    {monthsInShort(name)}
                  </TableHead>
                ))}
              </TableRow>
            </thead>
            <tbody>
              {comparison.history
                .filter((row) => row.points.some((point) => point?.value))
                .map((row) => (
                  <TableRow key={row.ticker}>
                    <TableCell className="pl-0 font-medium">{names.get(row.ticker) ?? row.ticker}</TableCell>
                    {row.points.map((point, index) => (
                      <TableCell key={comparison.history_quarters[index]} className="text-right whitespace-nowrap">
                        <PointValue point={point} />
                      </TableCell>
                    ))}
                  </TableRow>
                ))}
            </tbody>
          </Table>
        </Panel>
      )}
      {all && (
        <>
          <Panel
            title={`All measures${all.calendar_quarter ? `, ${monthsOf(all.calendar_quarter)}` : ""}`}
            id="measures"
            note={
              <>
                {all.name}. Each figure is linked to its evidence. An asterisk indicates limited comparability, n/a a measure
                that does not apply to the company, and a dash a value that is not on record. The <TextLink href="/guide#measures">guide</TextLink>{" "}
                defines each measure.
              </>
            }
          >
            <ComparisonTable comparison={all} />
          </Panel>
          {lines.length > 0 && (
            <Panel
              title="Business lines"
              id="business"
              note="Each company defines its own segments, and the figures are therefore not ranked. A dash indicates that the company does not report the figure."
            >
              <BusinessLines items={lines} members={all.members} />
            </Panel>
          )}
          <Panel title="Limits of the comparison" id="limits">
            <ComparisonLimits items={all.limitations} />
          </Panel>
        </>
      )}
    </>
  );
}
