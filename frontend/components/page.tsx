// Pieces every page uses.
import Link from "next/link";

import { Engraving } from "@/components/engraving";
import type { Schemas } from "@/lib/api/client";
import { cn } from "@/lib/utils";

/** The ink band that opens every page. `below` sits in it, under the title. */
export function PageHeader({
  title,
  children,
  actions,
  below,
  engraving,
  belowIsWide = false,
}: {
  title: React.ReactNode;
  children?: React.ReactNode;
  actions?: React.ReactNode;
  below?: React.ReactNode;
  engraving?: number[];
  /** `below` spans the band: the engraving then stays beside the title. */
  belowIsWide?: boolean;
}) {
  return (
    <header className="bleed page-grid relative isolate overflow-hidden bg-ink text-ink-foreground [&_a]:outline-ink-foreground">
      <Engraving values={engraving} short={belowIsWide} />
      <div className="relative flex flex-col gap-8 pt-8 pb-9 md:pt-12 md:pb-11">
        <div className="flex flex-wrap items-end justify-between gap-x-8 gap-y-5">
          <div className="flex max-w-3xl flex-col gap-2">
            <h1 className="type-wide text-3xl leading-tight font-bold break-words md:text-4xl">{title}</h1>
            {children && <div className="max-w-[65ch] text-ink-muted">{children}</div>}
          </div>
          {actions}
        </div>
        {below}
      </div>
    </header>
  );
}

/** A white sheet: one part of a page. */
export function Panel({
  title,
  note,
  actions,
  className,
  children,
  ...props
}: Omit<React.ComponentProps<"section">, "title"> & {
  title?: React.ReactNode;
  note?: React.ReactNode;
  actions?: React.ReactNode;
}) {
  return (
    <section
      className={cn(
        "@container flex min-w-0 flex-col gap-5 rounded-xl border bg-card p-4 sm:p-6",
        className,
      )}
      {...props}
    >
      {title && (
        <div className="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-1">
          <h2 className="type-wide text-lg leading-snug font-semibold">{title}</h2>
          {actions}
          {note && (
            <div className="basis-full text-sm text-muted-foreground">
              <p className="max-w-[75ch]">{note}</p>
            </div>
          )}
        </div>
      )}
      {children}
    </section>
  );
}

/** Something to know before reading on. */
export function Notice({ warn = false, children }: { warn?: boolean; children: React.ReactNode }) {
  return (
    <div
      role="note"
      className={cn(
        "flex flex-col gap-1.5 rounded-xl border px-4 py-3 text-sm sm:px-6 [&>*]:max-w-[90ch]",
        warn ? "border-amber-400 bg-amber-50 text-amber-950" : "bg-secondary",
      )}
    >
      {children}
    </div>
  );
}

export function TextLink({ href, children }: { href: string; children: React.ReactNode }) {
  return (
    <Link href={href} className="underline decoration-ring/50 underline-offset-4 transition-colors hover:decoration-current">
      {children}
    </Link>
  );
}

export const CHIP =
  "rounded-md border border-input bg-card px-1.5 py-0.5 text-xs whitespace-nowrap tabular-nums text-muted-foreground transition-colors hover:border-ring hover:text-foreground";

export function EvidenceLink({ id }: { id: string }) {
  return (
    <Link
      href={`/evidence/${id}`}
      aria-label={`Evidence ${id}`}
      className={CHIP}
    >
      {id}
    </Link>
  );
}

export function Tag({ children }: { children: React.ReactNode }) {
  return (
    <span className="inline-block rounded-md bg-secondary px-2 py-0.5 text-xs whitespace-nowrap first-letter:uppercase">{children}</span>
  );
}

const STATES: Record<string, string> = {
  missing_input: "Input missing",
  needs_review: "Needs review",
  not_meaningful: "Not meaningful",
  not_applicable: "Not applicable",
  not_reported: "Not reported",
};

export function stateLabel(state: string) {
  return STATES[state] ?? state;
}

/** A metric's value linked to its evidence, or why there is none. Never a blank or a zero. */
export function PointValue({ point }: { point: Schemas["MetricPoint"] | null }) {
  if (point === null) return <span className="text-muted-foreground">No data</span>;
  return (
    <Link
      href={`/evidence/${point.evidence_id}`}
      title={point.reason ?? undefined}
      className={
        point.shown === null
          ? "text-muted-foreground underline decoration-dotted underline-offset-4"
          : "tabular-nums hover:underline"
      }
    >
      {point.shown ?? stateLabel(point.state)}
    </Link>
  );
}

type Check = Schemas["FigureValidation"]["check"];

/** How far a figure was compared with print. A program that finds the same number is not a
 * person who read the page, and the words keep the two apart. */
export const CHECKS: Record<Check, string> = {
  human_reviewed: "Human reviewed",
  programmatically_matched: "Programmatically matched",
  partially_matched: "Partially matched",
  not_checked: "Not checked",
  unresolved: "Unresolved",
};

export function validationReason({ check, compared, matched, origin, reason, applies }: Schemas["FigureValidation"]) {
  if (!applies || compared === 0) return reason;
  const values = origin === "synthetic" ? "invented values" : "printed values";
  if (check === "programmatically_matched") {
    return `A program found all ${compared} ${values} it compared.`;
  }
  if (check === "partially_matched") {
    return `A program found ${matched} of the ${compared} ${values} it compared.`;
  }
  return reason;
}

/** How far the figure was checked. Green is kept for a person's review. */
export function ValidationTag({
  validation,
}: {
  validation: Schemas["FigureValidation"] | null;
}) {
  const label =
    validation && !validation.applies
      ? "Not supported for this company"
      : CHECKS[validation?.check ?? "not_checked"];
  if (validation?.check === "human_reviewed") {
    return (
      <span className="inline-block rounded-md bg-emerald-100 px-2 py-0.5 text-xs whitespace-nowrap text-emerald-950">
        {label}
      </span>
    );
  }
  return (
    <span
      title={validation ? validationReason(validation) : undefined}
      className="inline-block rounded-md border border-dashed border-input px-2 py-0.5 text-xs"
    >
      {label}
    </span>
  );
}

export function Limitations({ items }: { items: string[] }) {
  if (items.length === 0) return null;
  return (
    <Notice>
      <strong>Before relying on this</strong>
      <ul className="flex list-disc flex-col gap-1 pl-5">
        {items.map((item) => (
          <li key={item}>{item}</li>
        ))}
      </ul>
    </Notice>
  );
}

/** The way back: the briefing sentences that rest on this. */
export function CitedBy({ citations }: { citations: Schemas["Citation"][] }) {
  if (citations.length === 0) return null;
  // A summary repeats a sentence of a later section: once here, with both places.
  const places = Map.groupBy(citations, (citation) => citation.text);
  return (
    <Panel title="Cited in">
      <ul className="flex flex-col divide-y text-sm">
        {[...places].map(([text, found]) => (
          <li key={text} className="flex flex-col gap-0.5 py-3 first:pt-0 last:pb-0">
            <span className="flex flex-wrap gap-x-4">
              {found.map(({ week_start, section }) => (
                <TextLink
                  key={`${week_start}/${section}`}
                  href={`/briefings/${week_start}#section-${section}`}
                >
                  Week of {formatDate(week_start)}, section {section}
                </TextLink>
              ))}
            </span>
            <span className="max-w-[75ch] text-muted-foreground">{text}</span>
          </li>
        ))}
      </ul>
    </Panel>
  );
}

/** A label and what it says, for the details of one thing. */
export function Details({ children }: { children: React.ReactNode }) {
  return (
    <dl className="grid gap-x-8 text-sm @lg:grid-cols-[max-content_1fr] [&_dd]:min-w-0 [&_dd]:pb-3 [&_dt]:text-muted-foreground @lg:[&_dt]:pb-3">
      {children}
    </dl>
  );
}

/** Any date in a text as the pages write it: "2026-10-25" as "25 Oct 2026". */
export function datesInWords(text: string) {
  return text.replace(/\b\d{4}-\d{2}-\d{2}\b/g, formatDate);
}

/** For tables: "$115.8 billion" as "$115.8B", "3.7 percentage points" as "3.7 pp". Only the
 * words change, never the number. */
export function shortAmount(shown: string) {
  return shown.replace(" billion", "B").replace(" million", "M").replace(" percentage points", " pp");
}

/** British dates, with every month in three letters: "30 Sep 2026", not "30 Sept 2026". */
export function formatDate(iso: string) {
  const day = new Date(iso).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  });
  return day.replace("Sept", "Sep");
}

/** A peer group's key in words: "it_services_networking" as "IT services networking". */
export function groupInWords(slug: string) {
  return slug.replaceAll("_", " ").replace(/^it\b/, "IT");
}

const EARLIER: Record<string, string> = {
  1: "one quarter earlier",
  2: "two quarters earlier",
  3: "three quarters earlier",
  4: "a year earlier",
  8: "two years earlier",
  12: "three years earlier",
};

/** "revenue / revenue[-4] - 1" in words. */
export function formulaInWords(formula: string) {
  return formula
    .replace(/\[-(\d+)\]/g, (_, back) => ` ${EARLIER[back] ?? `${back} quarters earlier`}`)
    .replaceAll("_", " ")
    .replaceAll(" / ", " \u00f7 ")
    .replaceAll(" - ", " \u2212 ");
}

/** "us-gaap:EarningsPerShareDiluted" or "ComputeAndNetworkingSegment", as filed, in words. */
export function nameInWords(filed: string) {
  const words = filed
    .replace(/^.*:/, "")
    .replace(/(?<=.)(Segment|Member)$/, "")
    .replace(/(?<=[a-z])(?=[A-Z])/g, " ")
    .toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** One sentence, what kind of statement it is, who wrote it, and what it rests on. */
export function Statement({
  text,
  label,
  confidence,
  byModel,
  children,
  ...props
}: React.ComponentProps<"li"> & {
  text: string;
  label: string;
  confidence?: string | null;
  byModel: boolean;
}) {
  return (
    <li
      className="grid gap-x-6 gap-y-1.5 border-t py-4 first:border-0 first:pt-0 last:pb-0 @2xl:grid-cols-[8.5rem_1fr]"
      {...props}
    >
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1 text-sm @2xl:flex-col">
        <span className="inline-block font-medium first-letter:uppercase">{label}</span>
        {confidence && (
          <span className="inline-block text-xs text-muted-foreground first-letter:uppercase">
            {confidence} confidence
          </span>
        )}
        {byModel && (
          <span className="rounded-md bg-ai-soft px-1.5 py-0.5 text-xs font-medium text-ai">
            Written by AI
          </span>
        )}
      </div>
      <div className="flex min-w-0 flex-col gap-2">
        <p className="max-w-[72ch]">{text}</p>
        <p className="flex flex-wrap items-center gap-1.5">{children}</p>
      </div>
    </li>
  );
}

export function ClaimList({ claims }: { claims: Schemas["Claim"][] }) {
  return (
    <ul className="flex flex-col">
      {claims.map((claim) => (
        <Statement
          key={claim.id}
          data-testid="claim"
          text={claim.text}
          label={claim.label}
          confidence={claim.confidence}
          byModel={claim.author === "model"}
        >
          {claim.evidence_ids.map((id) => (
            <EvidenceLink key={id} id={id} />
          ))}
        </Statement>
      ))}
    </ul>
  );
}
