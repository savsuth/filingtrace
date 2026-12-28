import type { Metadata } from "next";

import { PageHeader, Panel, TextLink } from "@/components/page";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import { apiGet } from "@/lib/api/client";

export const metadata: Metadata = { title: "Coverage" };

const STATES = [
  ["present", "Present"],
  ["needs_review", "Needs review"],
  ["pending", "Pending"],
  ["failed", "Failed"],
  ["not_reported", "Not reported"],
  ["not_applicable", "Not applicable"],
] as const;

export default async function Coverage() {
  const rows = await apiGet("/api/v1/coverage");
  const covered = rows.filter((row) => row.filings > 0);
  const awaiting = rows.filter((row) => row.filings === 0);
  return (
    <>
      <PageHeader title="Coverage">
        Which quarterly inputs are on record for each company, and why the rest are missing.
      </PageHeader>
      <Panel
        title="Inputs by company"
        note="A missing input is never treated as zero. A figure matches when every value compared agrees with the printed filing."
      >
        {rows.length === 0 && <p>No companies are loaded.</p>}
        {covered.length > 0 && (
          <Table>
            <thead>
              <TableRow className="hover:bg-transparent">
                <TableHead className="pl-0">Company</TableHead>
                <TableHead className="text-right">Filings</TableHead>
                <TableHead className="text-right">Unreadable</TableHead>
                {STATES.map(([key, name]) => (
                  <TableHead key={key} className="text-right">
                    {name}
                  </TableHead>
                ))}
                <TableHead className="text-right">Figures matching</TableHead>
              </TableRow>
            </thead>
            <tbody>
              {covered.map((row) => (
                <TableRow key={row.ticker}>
                  <TableCell className="pl-0 font-medium">
                    <TextLink href={`/companies/${row.ticker}`}>{row.name}</TextLink>
                  </TableCell>
                  {[
                    row.filings,
                    row.unreadable_filings,
                    ...STATES.map(([key]) => row.cells[key] ?? 0),
                  ].map((count, index) => (
                    <TableCell
                      key={index}
                      className={`text-right tabular-nums ${count === 0 ? "text-muted-foreground" : ""}`}
                    >
                      {count}
                    </TableCell>
                  ))}
                  <TableCell className="text-right tabular-nums">
                    <TextLink href={`/companies/${row.ticker}#validation`}>
                      {Object.keys(row.validation).length === 0
                        ? "Not compared"
                        : `${row.figures_agreeing} of ${Object.entries(row.validation)
                            .filter(([status]) => status !== "unsupported")
                            .reduce((sum, [, count]) => sum + count, 0)}`}
                    </TextLink>
                  </TableCell>
                </TableRow>
              ))}
            </tbody>
          </Table>
        )}
      </Panel>
      {awaiting.length > 0 && (
        <Panel title={`Awaiting filings (${awaiting.length})`}>
          <ul className="grid gap-x-6 gap-y-1.5 text-sm sm:grid-cols-2 md:grid-cols-3 lg:grid-cols-4">
            {awaiting.map((row) => (
              <li key={row.ticker}>
                <TextLink href={`/companies/${row.ticker}`}>{row.name}</TextLink>
              </li>
            ))}
          </ul>
        </Panel>
      )}
    </>
  );
}
