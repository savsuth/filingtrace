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
