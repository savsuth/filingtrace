// The core companies side by side: what moved, who disagrees, and what cannot be compared.
import Link from "next/link";

import { EvidenceLink, Statement, TextLink, shortAmount, withSign } from "@/components/page";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import type { Schemas } from "@/lib/api/client";

type Comparison = Schemas["CrossCompany"];
type Development = Schemas["Development"];
type Move = Schemas["Move"];

const VERDICTS: Record<Development["verdict"], string> = {
  shared: "Shared",
  opposite: "Opposite moves",
  mixed: "No common direction",
  single: "One company only",
  too_few: "Too few companies",
  unknown: "No data yet",
  unmeasured: "Not measured",
};

/** The verdict of a theme, unless its measures disagree: then each finding states its own. */
function agreed(findings: Development["findings"]) {
  return new Set(findings.map((finding) => finding.verdict)).size < 2;
}

function Evidence({ moves }: { moves: Move[] }) {
  const ids = moves.flatMap((move) => [move.now, move.before]).flatMap((side) => side?.evidence ?? []);
  return [...new Set(ids)].map((id) => <EvidenceLink key={id} id={id} />);
}

/** Company names for the ones that filed; the others are only counted elsewhere. */
export function withData(comparison: Comparison) {
  return comparison.members.filter((member) => member.latest_quarter ?? member.quarter);
}

/** One line for each theme, with the finding that says the most. */
export function Developments({ items }: { items: Development[] }) {
  return (
    <ul className="flex flex-col">
      {items.map((item) => {
        const findings = item.findings.filter((finding) => finding.moves.length > 0);
        return (
          <li
            key={item.key}
            data-testid="development"
            className="grid gap-x-6 gap-y-1.5 border-t py-4 first:border-0 first:pt-0 last:pb-0 @2xl:grid-cols-[13rem_1fr]"
          >
            <div className="text-sm">
              <p className="font-medium">{item.name}</p>
              <p className="text-xs text-muted-foreground">
                {agreed(findings) ? VERDICTS[item.verdict] : "Measures differ"}
              </p>
            </div>
            <div className="flex min-w-0 flex-col gap-3">
              {findings.map((finding) => (
                <div key={finding.metric_key} className="flex flex-col gap-1.5">
                  <p className="max-w-[72ch]">
                    {!agreed(findings) && <strong className="font-medium">{VERDICTS[finding.verdict]}. </strong>}
                    {finding.text}
                  </p>
                  <p className="flex flex-wrap gap-1.5">
                    <Evidence moves={finding.moves} />
                  </p>
                </div>
              ))}
              {item.concentration.map((share) => (
                <div key={share.ticker} className="flex flex-col gap-1.5">
                  <p className="max-w-[72ch]">{share.text}</p>
                  <p className="flex flex-wrap gap-1.5">
                    {share.evidence.map((id) => (
                      <EvidenceLink key={id} id={id} />
                    ))}
                  </p>
                </div>
              ))}
              {findings.length + item.concentration.length === 0 && (
                <p className="text-muted-foreground">
                  {item.limit ?? "No company has reported the figures this needs."}
                </p>
              )}
              {findings.length + item.concentration.length > 0 && item.limit && (
                <p className="max-w-[72ch] text-sm text-muted-foreground">{item.limit}</p>
              )}
            </div>
          </li>
        );
      })}
    </ul>
  );
}

export function Divergences({ items }: { items: Comparison["divergences"] }) {
  return (
    <ul className="flex flex-col">
      {items.map((item) => (
        <Statement key={item.metric_key} text={item.text} label={item.name} byModel={false}>
          <Evidence moves={[...item.up, ...item.down]} />
        </Statement>
      ))}
    </ul>
  );
}

type Risk = { key: string; ticker: string; name: string; text: string; evidence: string[] };

/** Figures of a company that pull against each other, and a growing share of its customers. */
export function risksOf(comparison: Comparison, ticker?: string): Risk[] {
  const names = new Map(comparison.members.map((member) => [member.ticker, member.name]));
  const nameOf = (key: string) => names.get(key) ?? key;
  const tensions = comparison.tensions.map((item) => ({
    key: `${item.ticker}/${item.key}`,
    ticker: item.ticker,
    name: nameOf(item.ticker),
    text: item.text,
    evidence: [
      ...new Set(
        item.moves.flatMap((move) => [move.now, move.before]).flatMap((side) => side?.evidence ?? []),
      ),
    ],
  }));
  const shares = new Map(
    comparison.developments
      .flatMap((item) => item.concentration)
      .filter((share) => share.rising)
      .map((share) => [
        share.ticker,
        { key: `${share.ticker}/customers`, ticker: share.ticker, name: nameOf(share.ticker), text: share.text, evidence: share.evidence },
      ]),
  );
  return [...tensions, ...shares.values()].filter((risk) => !ticker || risk.ticker === ticker);
}

export function Risks({ items }: { items: Risk[] }) {
  return (
    <ul className="flex flex-col">
      {items.map((item) => (
        <Statement key={item.key} text={item.text} label={item.name} byModel={false}>
          {item.evidence.map((id) => (
            <EvidenceLink key={id} id={id} />
          ))}
        </Statement>
      ))}
    </ul>
  );
}

/** What only one company reports, such as a cloud segment: shown, never compared. */
export function BusinessLines({ items, members }: { items: Comparison["specific"]; members: Comparison["members"] }) {
  const names = new Map(members.map((member) => [member.ticker, member.name]));
  return (
    <Table>
      <thead>
        <TableRow className="hover:bg-transparent">
          <TableHead className="pl-0">Company</TableHead>
          <TableHead>Business</TableHead>
          <TableHead className="text-right">Revenue</TableHead>
          <TableHead className="text-right">Growth, year over year</TableHead>
          <TableHead className="text-right">Operating margin</TableHead>
          <TableHead>Evidence</TableHead>
        </TableRow>
      </thead>
      <tbody>
        {items.flatMap((company) =>
          company.lines.map((line) => (
            <TableRow key={`${company.ticker}/${line.name}`}>
              <TableCell className="pl-0 font-medium">
                <TextLink href={`/companies/${company.ticker}#segments`}>{names.get(company.ticker) ?? company.ticker}</TextLink>
              </TableCell>
              <TableCell>{line.name}</TableCell>
              <TableCell className="text-right tabular-nums">{shortAmount(line.shown_revenue)}</TableCell>
              <TableCell className="text-right tabular-nums">{line.shown_growth ? withSign(line.shown_growth) : "\u2013"}</TableCell>
              <TableCell className="text-right tabular-nums">{line.shown_margin ?? "\u2013"}</TableCell>
              <TableCell>
                <span className="flex flex-wrap gap-1">
                  {line.evidence.map((id) => (
                    <EvidenceLink key={id} id={id} />
                  ))}
                </span>
              </TableCell>
            </TableRow>
          )),
        )}
      </tbody>
    </Table>
  );
}

/** Every measure for every company that filed. A figure that means something else is marked. */
export function ComparisonTable({ comparison }: { comparison: Comparison }) {
  const members = withData(comparison);
  return (
    <Table data-testid="comparison-table">
      <thead>
        <TableRow className="hover:bg-transparent">
          <TableHead className="pl-0">Measure</TableHead>
          {members.map((member) => (
            <TableHead key={member.ticker} className="text-right">
              <TextLink href={`/companies/${member.ticker}`}>{member.ticker}</TextLink>
              <span className="block text-xs font-normal text-muted-foreground">{member.quarter}</span>
            </TableHead>
          ))}
        </TableRow>
      </thead>
      {comparison.sections.map((section) => (
        <tbody key={section.title}>
          <TableRow className="hover:bg-transparent">
            <th colSpan={members.length + 1} scope="colgroup" className="pt-5 pb-2 text-left text-sm font-semibold">
              {section.title}
            </th>
          </TableRow>
          {section.rows.map((row) => (
            <TableRow key={row.key}>
              <TableCell className="pl-0 whitespace-normal">{row.name}</TableCell>
              {members.map((member) => {
                const cell = row.cells.find((item) => item.ticker === member.ticker)!;
                const marked = cell.use === "limited" || cell.use === "excluded";
                return (
                  <TableCell key={member.ticker} title={cell.why ?? undefined} className="text-right tabular-nums">
                    {cell.shown && cell.evidence ? (
                      <Link href={`/evidence/${cell.evidence}`} className="hover:underline">
                        {shortAmount(cell.shown)}
                        {marked && <sup aria-label="limited comparability">*</sup>}
                      </Link>
                    ) : (
                      <span className="text-muted-foreground">
                        {cell.use === "not_applicable" ? "n/a" : "\u2013"}
                      </span>
                    )}
                  </TableCell>
                );
              })}
            </TableRow>
          ))}
        </tbody>
      ))}
    </Table>
  );
}

export function ComparisonLimits({ items }: { items: string[] }) {
  return (
    <ul className="flex max-w-[80ch] list-disc flex-col gap-1.5 pl-5 text-sm">
      {items.map((item) => (
        <li key={item}>{item}</li>
      ))}
    </ul>
  );
}
