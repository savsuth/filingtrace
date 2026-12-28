import type { Metadata } from "next";

import { ComparisonLimits, ComparisonTable, withData } from "@/components/comparison";
import { PeerBarChart } from "@/components/charts/peer-bar-chart";
import { PageHeader, Panel, PointValue, TextLink, formulaInWords } from "@/components/page";
import { Button } from "@/components/ui/button";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import { apiGet, apiGetOr404 } from "@/lib/api/client";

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
          <p>Nothing to compare yet. Metrics appear once a filing is processed.</p>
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
  return (
    <>
      <PageHeader title="Peers">{comparison.group.description}</PageHeader>
      <Panel
        title={
          comparison.metric.name +
          (comparison.calendar_quarter
            ? `, quarters nearest ${comparison.calendar_quarter}`
            : "")
        }
        note={`Formula: ${formulaInWords(comparison.metric.formula)}`}
      >
        <form className="flex flex-wrap items-end gap-3" key={`${slug}/${metric}`}>
          <Choice
            label="Group"
            name="group"
            value={slug}
            options={groups.map((g) => [g.slug, g.name])}
          />
          <Choice
            label="Metric"
            name="metric"
            value={metric}
            options={metrics.map((m) => [m.key, m.name])}
          />
          <Button type="submit" className="h-10 px-5">
            Compare
          </Button>
        </form>
        {quarter && (
          <p className="text-sm text-muted-foreground">
            Showing an earlier quarter.{" "}
            <TextLink href={`/peers?group=${slug}&metric=${metric}`}>Show the latest</TextLink>
          </p>
        )}
        {known.length > 1 && <PeerBarChart comparison={comparison} />}
        {known.length === 1 && (
          <p className="rounded-lg bg-muted px-4 py-3 text-sm">
            Only {known[0].name} has this metric so far. A comparison needs at least two companies.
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
                      {formulaInWords(row.point.reason)}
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
                  {row.ticker}: {row.limit}
                  {!row.ranked && " Left out of the chart and the median."}
                </li>
              ))}
            </ul>
          </div>
        )}
      </Panel>
      {known.length > 0 && comparison.history_quarters.length > 1 && (
        <Panel title={`${comparison.metric.name} over time`} note="By the calendar quarter nearest each fiscal quarter.">
          <Table data-testid="peer-history">
            <thead>
              <TableRow className="hover:bg-transparent">
                <TableHead className="pl-0">Company</TableHead>
                {comparison.history_quarters.map((name) => (
                  <TableHead key={name} className="text-right">
                    {name}
                  </TableHead>
                ))}
              </TableRow>
            </thead>
            <tbody>
              {comparison.history
                .filter((row) => row.points.some((point) => point?.value))
                .map((row) => (
                  <TableRow key={row.ticker}>
                    <TableCell className="pl-0 font-medium">{row.ticker}</TableCell>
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
      {core && slug === core.slug && withData(core).length > 0 && (
        <>
          <Panel
            title={`All measures${core.calendar_quarter ? `, quarters nearest ${core.calendar_quarter}` : ""}`}
            note="Every figure links to its evidence. An asterisk marks a figure with limited comparability."
          >
            <ComparisonTable comparison={core} />
          </Panel>
          <Panel title="What cannot be compared">
            <ComparisonLimits items={core.limitations} />
          </Panel>
        </>
      )}
    </>
  );
}
