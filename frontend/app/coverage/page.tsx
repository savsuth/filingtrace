import type { Metadata } from "next";

import { PageHeader, TextLink } from "@/components/page";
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
  return (
    <>
      <PageHeader title="Coverage">
        For every company, how many quarterly inputs are known and why the others are not. An
        input that is missing is never treated as zero.
      </PageHeader>
      {rows.length === 0 ? (
        <p>No companies are loaded.</p>
      ) : (
        <Table>
          <thead>
            <TableRow>
              <TableHead>Company</TableHead>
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
            {rows.map((row) => (
              <TableRow key={row.ticker}>
                <TableCell>
                  <TextLink href={`/companies/${row.ticker}`}>{row.name}</TextLink>
                </TableCell>
                {row.filings === 0 ? (
                  <TableCell colSpan={STATES.length + 2} className="text-muted-foreground">
                    no filings collected
                  </TableCell>
                ) : (
                  [row.filings, row.unreadable_filings, ...STATES.map(([key]) => row.cells[key] ?? 0)].map(
                    (count, index) => (
                      <TableCell
                        key={index}
                        className={`text-right tabular-nums ${count === 0 ? "text-muted-foreground" : ""}`}
                      >
                        {count}
                      </TableCell>
                    ),
                  )
                )}
              </TableRow>
            ))}
          </tbody>
        </Table>
      )}
    </>
  );
}
