// Pieces every page uses.
import Link from "next/link";

import type { Schemas } from "@/lib/api/client";

export function PageHeader({
  title,
  children,
}: {
  title: string;
  children?: React.ReactNode;
}) {
  return (
    <header className="flex flex-col gap-1">
      <h1 className="text-2xl font-semibold">{title}</h1>
      {children && <div className="text-muted-foreground">{children}</div>}
    </header>
  );
}

export function TextLink({ href, children }: { href: string; children: React.ReactNode }) {
  return (
    <Link href={href} className="underline decoration-border underline-offset-4 hover:decoration-foreground">
      {children}
    </Link>
  );
}

export function EvidenceLink({ id }: { id: string }) {
  return (
    <Link
      href={`/evidence/${id}`}
      aria-label={`Evidence ${id}`}
      className="rounded border px-1 font-mono text-xs text-muted-foreground hover:text-foreground"
    >
      {id}
    </Link>
  );
}

export function Tag({ children }: { children: React.ReactNode }) {
  return (
    <span className="rounded bg-muted px-1.5 py-0.5 text-xs whitespace-nowrap">{children}</span>
  );
}

const STATES: Record<string, string> = {
  missing_input: "input missing",
  needs_review: "needs review",
  not_meaningful: "not meaningful",
  not_applicable: "not applicable",
  not_reported: "not reported",
};

export function stateLabel(state: string) {
  return STATES[state] ?? state;
}

/** A metric's value linked to its evidence, or why there is none. Never a blank or a zero. */
export function PointValue({ point }: { point: Schemas["MetricPoint"] | null }) {
  if (point === null) return <span className="text-muted-foreground">no data</span>;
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

const VALIDATION: Record<string, string> = {
  validated: "validated against a real filing",
  provisional: "provisional: not validated",
  reconciled_synthetic: "agrees with invented statements only",
  contradicted: "contradicted by a printed statement",
  awaiting_evidence: "awaiting evidence",
  unsupported: "not supported for this company",
};

export function validationLabel(status: string) {
  return VALIDATION[status] ?? status.replaceAll("_", " ");
}

/** Whether a person checked the figure. Only "validated" ever looks like a confirmation. */
export function ValidationTag({
  validation,
}: {
  validation: Schemas["FigureValidation"] | null;
}) {
  if (validation?.status === "validated") {
    return (
      <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-xs whitespace-nowrap text-emerald-950">
        {validationLabel(validation.status)}
      </span>
    );
  }
  return (
    <span
      title={validation?.reason}
      className="rounded border border-dashed px-1.5 py-0.5 text-xs whitespace-nowrap"
    >
      {validation ? validationLabel(validation.status) : "never checked"}
    </span>
  );
}

export function Limitations({ items }: { items: string[] }) {
  if (items.length === 0) return null;
  return (
    <div role="note" className="rounded border p-3 text-sm">
      <strong>Before relying on this</strong>
      <ul className="list-disc pl-5">
        {items.map((item) => (
          <li key={item}>{item}</li>
        ))}
      </ul>
    </div>
  );
}

/** The way back: the briefing sentences that rest on this. */
export function CitedBy({ citations }: { citations: Schemas["Citation"][] }) {
  if (citations.length === 0) return null;
  return (
    <section className="flex flex-col gap-2">
      <h2 className="text-lg font-semibold">Used in briefings</h2>
      <ul className="flex flex-col gap-2 text-sm">
        {citations.map((citation) => (
          <li key={`${citation.week_start}/${citation.section}/${citation.text}`}>
            <TextLink href={`/briefings/${citation.week_start}#section-${citation.section}`}>
              Week of {formatDate(citation.week_start)}, section {citation.section}
            </TextLink>
            : {citation.text}
          </li>
        ))}
      </ul>
    </section>
  );
}

export function formatDate(iso: string) {
  return new Date(iso).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  });
}

export function ClaimList({ claims }: { claims: Schemas["Claim"][] }) {
  return (
    <ul className="flex flex-col gap-3">
      {claims.map((claim) => (
        <li key={claim.id} className="flex flex-col gap-1" data-testid="claim">
          <p>{claim.text}</p>
          <p className="flex flex-wrap items-center gap-1">
            <Tag>{claim.label}</Tag>
            {claim.confidence && <Tag>{claim.confidence} confidence</Tag>}
            {claim.author === "model" && <Tag>written by a model</Tag>}
            {claim.evidence_ids.map((id) => (
              <EvidenceLink key={id} id={id} />
            ))}
          </p>
        </li>
      ))}
    </ul>
  );
}
