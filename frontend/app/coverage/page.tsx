import type { Metadata } from "next";

import { CHECKS, PageHeader, Panel, TextLink } from "@/components/page";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import { apiGet } from "@/lib/api/client";

export const metadata: Metadata = { title: "Coverage" };

const STATES = [
  ["present", "On record"],
  ["needs_review", "Under review"],
  ["pending", "Not read yet"],
  ["failed", "Could not be read"],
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
        Which figures are on record for each company, why the rest are missing, and how far they were checked.
      </PageHeader>
      <Panel
        title="Quarterly figures by company"
        note="How many of the figures the calculations need are on record. A missing figure is never treated as zero."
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
                </TableRow>
              ))}
            </tbody>
          </Table>
        )}
      </Panel>
      {covered.length > 0 && (
        <>
          <Panel title="Quarters and amounts read">
            <Table>
              <thead>
                <TableRow className="hover:bg-transparent">
                  <TableHead className="pl-0">Company</TableHead>
                  <TableHead>Quarters with figures</TableHead>
                  <TableHead>Missing quarters</TableHead>
                  <TableHead className="text-right">Amounts read</TableHead>
                  <TableHead className="text-right">Amounts set aside</TableHead>
                </TableRow>
              </thead>
              <tbody>
                {covered.map((row) => (
                  <TableRow key={row.ticker}>
                    <TableCell className="pl-0 font-medium">{row.name}</TableCell>
                    <TableCell>
                      {row.quarters > 0
                        ? `${row.quarters}, ${row.first_quarter} to ${row.latest_quarter}`
                        : "None"}
                    </TableCell>
                    <TableCell className="whitespace-normal">
                      {row.missing_quarters.length > 0 ? row.missing_quarters.join(", ") : "None"}
                    </TableCell>
                    <TableCell className="text-right tabular-nums">{row.facts.toLocaleString("en-US")}</TableCell>
                    <TableCell className="text-right tabular-nums">{row.unsupported_facts.toLocaleString("en-US")}</TableCell>
                  </TableRow>
                ))}
              </tbody>
            </Table>
            <p className="max-w-[75ch] text-sm text-muted-foreground">
              Some amounts are tagged in a way that is not supported yet. They are set aside and never
              used.
            </p>
          </Panel>
          <Panel
            title="How far figures were checked"
            id="checks"
            note="Programmatically matched means that a program found the same number in the printed filing. Only a person's review counts as human reviewed."
          >
            <Table data-testid="checks">
              <thead>
                <TableRow className="hover:bg-transparent">
                  <TableHead className="pl-0">Company</TableHead>
                  {Object.values(CHECKS).map((name) => (
                    <TableHead key={name} className="text-right">
                      {name}
                    </TableHead>
                  ))}
                </TableRow>
              </thead>
              <tbody>
                {covered.map((row) => (
                  <TableRow key={row.ticker}>
                    <TableCell className="pl-0 font-medium">
                      <TextLink href={`/companies/${row.ticker}#validation`}>{row.name}</TextLink>
                    </TableCell>
                    {Object.keys(row.checks).length === 0 ? (
                      <TableCell colSpan={5} className="text-right">
                        No figure has been checked
                      </TableCell>
                    ) : (
                      Object.keys(CHECKS).map((key) => (
                        <TableCell key={key} className="text-right tabular-nums">
                          {row.checks[key] ?? 0}
                        </TableCell>
                      ))
                    )}
                  </TableRow>
                ))}
              </tbody>
            </Table>
          </Panel>
        </>
      )}
      {awaiting.length > 0 && (
        <Panel
          title={`Peers not covered (${awaiting.length})`}
          note="Peer groups name these companies, but no filing of theirs is stored. No comparison includes them."
        >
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
