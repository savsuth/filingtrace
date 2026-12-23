import type { Metadata } from "next";

import { PeerBarChart } from "@/components/charts/peer-bar-chart";
import { PageHeader, PointValue, TextLink } from "@/components/page";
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
    <label className="flex flex-col gap-1 text-sm">
      {label}
      <select name={name} defaultValue={value} className="h-8 rounded-md border bg-background px-2">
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
        <p>Nothing can be compared yet: no metric has been calculated.</p>
      </>
    );
  }
  const largest = groups.reduce((a, b) => (b.tickers.length > a.tickers.length ? b : a));
  const slug = first(query.group) ?? largest.slug;
  const metric = first(query.metric) ?? metrics[0].key;
  const asked = first(query.quarter);
  const quarter = asked && /^\d{4}Q[1-4]$/.test(asked) ? asked : undefined;
  const comparison = await apiGetOr404("/api/v1/peer-groups/{slug}/compare", {
    path: { slug },
    query: { metric, quarter },
  });
  return (
    <>
      <PageHeader title="Peers">{comparison.group.description}</PageHeader>
      <form className="flex flex-wrap items-end gap-3" key={`${slug}/${metric}`}>
        <Choice label="Group" name="group" value={slug} options={groups.map((g) => [g.slug, g.name])} />
        <Choice
          label="Metric"
          name="metric"
          value={metric}
          options={metrics.map((m) => [m.key, m.name])}
        />
        <Button type="submit">Compare</Button>
      </form>
      <section className="flex flex-col gap-3">
        <h2 className="text-lg font-semibold">
          {comparison.metric.name}
          {comparison.calendar_quarter && `, quarters nearest ${comparison.calendar_quarter}`}
        </h2>
        {quarter && (
          <p className="text-sm text-muted-foreground">
            An earlier quarter was asked for.{" "}
            <TextLink href={`/peers?group=${slug}&metric=${metric}`}>Show the latest</TextLink>
          </p>
        )}
        <PeerBarChart comparison={comparison} />
        <Table>
          <thead>
            <TableRow>
              <TableHead>Company</TableHead>
              <TableHead>Fiscal quarter</TableHead>
              <TableHead>{comparison.metric.name}</TableHead>
              <TableHead>Note</TableHead>
            </TableRow>
          </thead>
          <tbody>
            {comparison.rows.map((row) => (
              <TableRow key={row.ticker}>
                <TableCell>
                  <TextLink href={`/companies/${row.ticker}`}>{row.name}</TextLink>
                </TableCell>
                <TableCell>{row.point?.quarter}</TableCell>
                <TableCell>
                  <PointValue point={row.point} />
                </TableCell>
                <TableCell className="text-xs text-muted-foreground">{row.point?.reason}</TableCell>
              </TableRow>
            ))}
          </tbody>
        </Table>
      </section>
    </>
  );
}
