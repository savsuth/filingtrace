import type { Metadata } from "next";
import Link from "next/link";

import { SectionNav } from "@/components/nav";
import {
  CHIP,
  EvidenceLink,
  Notice,
  PageHeader,
  Panel,
  Statement,
  Tag,
  TextLink,
  datesInWords,
  shortAmount,
} from "@/components/page";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import { type Schemas, apiGetOr404 } from "@/lib/api/client";
import { cn } from "@/lib/utils";

type Props = PageProps<"/companies/[ticker]/report">;

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  return { title: `${(await params).ticker.toUpperCase()} report` };
}

function ReportTable({ table }: { table: Schemas["ReportTable"] }) {
  return (
    <figure className="flex flex-col gap-3">
      {table.caption && (
        <figcaption className="text-sm font-semibold">{datesInWords(table.caption.replace(/:$/, ""))}</figcaption>
      )}
      <Table className="text-[0.8125rem] [&_td:not(:first-child)]:whitespace-nowrap">
        <thead>
          <TableRow className="hover:bg-transparent">
            {table.header.map((name, index) => (
              <TableHead key={name} className={index > 0 ? "text-right" : "pl-0"}>
                <span className="inline-block first-letter:uppercase">{datesInWords(name)}</span>
              </TableHead>
            ))}
          </TableRow>
        </thead>
        <tbody>
          {table.rows.map((row) => (
            <TableRow key={row.name}>
              <TableCell className="pl-0">{row.name}</TableCell>
              {row.cells.map((cell, index) => (
                <TableCell key={index} className="text-right tabular-nums">
                  {cell.evidence ? (
                    <Link
                      href={`/evidence/${cell.evidence}`}
                      className="decoration-1 underline-offset-4 hover:underline"
                    >
                      {shortAmount(cell.shown)}
                    </Link>
                  ) : (
                    shortAmount(cell.shown)
                  )}
                </TableCell>
              ))}
            </TableRow>
          ))}
        </tbody>
      </Table>
    </figure>
  );
}

/** A stored value leads to its evidence, a page to the document it is in. */
function Source({ id, places }: { id: string; places: Map<string, string> }) {
  if (/^[MFHXC]\d+$/.test(id)) return <EvidenceLink id={id} />;
  const url = places.get(id.replace(/ p\.\d+$/, ""));
  if (!url) return <Tag>{id}</Tag>;
  return (
    <a
      href={url}
      rel="noreferrer"
      className={CHIP}
    >
      {id}
    </a>
  );
}

export default async function CompanyReport({ params }: Props) {
  const { ticker } = await params;
  const [{ report, is_current }, company] = await Promise.all([
    apiGetOr404("/api/v1/companies/{ticker}/report", { path: { ticker } }),
    apiGetOr404("/api/v1/companies/{ticker}", { path: { ticker } }),
  ]);
  const filed = new Map(company.filing_list.map((filing) => [filing.accession_no, filing.url]));
  const places = new Map(
    report.documents.flatMap((document) => {
      const url = document.url ?? filed.get(document.accession_no ?? "");
      return url ? [[document.key, url] as [string, string]] : [];
    }),
  );
  return (
    <>
      <PageHeader
        title={`${company.name} report`}
        actions={
          <Link
            href={`/companies/${report.ticker}`}
            className="rounded-lg border border-ink-muted bg-ink px-4 py-2.5 font-medium transition-colors hover:bg-ink-foreground hover:text-ink"
          >
            View all figures
          </Link>
        }
      >
        Based on {report.filings.length} filings. {report.latest}
      </PageHeader>
      {!is_current && (
        <Notice warn>
          <p>
            <strong>Out of date.</strong> The filings on record have changed since this was written.
          </p>
        </Notice>
      )}
      <div className="grid gap-6 lg:grid-cols-[14rem_1fr] lg:gap-10">
        <div className="hidden lg:block">
          <div className="sticky top-6">
            <SectionNav
              vertical
              label="Sections"
              sections={report.sections.map((section) => [
                `section-${section.number}`,
                section.title,
              ])}
            />
          </div>
        </div>
        <div className="flex min-w-0 flex-col gap-6">
          <Notice>
            {report.warnings.map((warning) => (
              <p key={warning.title}>
                <strong>{warning.title}</strong> {datesInWords(warning.text)}
              </p>
            ))}
            <p>
              <strong>How to read it.</strong> Tables and calculated statements come from stored
              figures. Statements marked{" "}
              <span className="rounded-md bg-ai-soft px-1.5 py-0.5 text-xs font-medium text-ai">
                Written by AI
              </span>{" "}
              cite the page they rest on. A fact is stated by a filing. An interpretation is a
              reading no filing states. A hypothesis may prove wrong.
            </p>
          </Notice>
          {report.sections.map((section) => (
            <Panel
              key={section.number}
              id={`section-${section.number}`}
              title={section.title}
              data-testid="report-section"
            >
              {section.tables.length > 0 && (
                <div className="flex flex-col gap-8">
                  {section.tables.map((table, index) => (
                    <ReportTable key={index} table={table} />
                  ))}
                </div>
              )}
              {section.statements.length > 0 && (
                <ul className={cn("flex flex-col", section.tables.length > 0 && "border-t pt-5")}>
                  {section.statements.map((statement) => (
                    <Statement
                      key={statement.text}
                      data-testid="statement"
                      text={datesInWords(statement.text)}
                      label={statement.label}
                      confidence={statement.confidence}
                      byModel={statement.author === "model"}
                    >
                      {[...new Set(statement.evidence)].map((id) => (
                        <Source key={id} id={id} places={places} />
                      ))}
                    </Statement>
                  ))}
                </ul>
              )}
              {section.missing && (
                <p className="text-muted-foreground">{datesInWords(section.missing)}</p>
              )}
            </Panel>
          ))}
          <Panel title="Sources">
            {report.documents.length === 0 && (
              <p className="text-sm">
                {report.filings.length} filings, listed on the{" "}
                <TextLink href={`/companies/${report.ticker}#filings`}>company page</TextLink>.
              </p>
            )}
            <ul className="flex flex-col gap-2.5 text-sm">
              {report.documents.map((document) => (
                <li key={document.key} className="grid gap-x-6 gap-y-1 @lg:grid-cols-[13rem_1fr]">
                  <span>
                    <Source id={document.key} places={places} />
                  </span>
                  {document.title}
                </li>
              ))}
            </ul>
          </Panel>
        </div>
      </div>
    </>
  );
}
