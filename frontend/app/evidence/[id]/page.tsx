import type { Metadata } from "next";

import { HypothesisCard } from "@/components/hypothesis";
import { PageHeader, Tag, TextLink, formatDate, stateLabel } from "@/components/page";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { type Schemas, apiGetOr404 } from "@/lib/api/client";

type Props = PageProps<"/evidence/[id]">;

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  return { title: `Evidence ${(await params).id}` };
}

function FilingLine({ filing }: { filing: Schemas["Filing"] }) {
  return (
    <span>
      {filing.form} {filing.accession_no}, accepted {formatDate(filing.accepted_at)}.{" "}
      {filing.url ? (
        <a href={filing.url} rel="noreferrer" className="underline underline-offset-4">
          Open at SEC
        </a>
      ) : (
        "Synthetic: there is no SEC page."
      )}
    </span>
  );
}

function Fact({ fact }: { fact: Schemas["SourceFact"] }) {
  const sign = { reported: "", minuend: "", subtrahend: "minus " }[fact.role];
  const period = fact.period_start
    ? `${formatDate(fact.period_start)} to ${formatDate(fact.period_end)}`
    : `at ${formatDate(fact.period_end)}`;
  return (
    <li className="border-l-2 pl-3 text-sm" data-testid="source-fact">
      <p>
        {sign}
        <strong className="tabular-nums">{fact.shown}</strong>{" "}
        <span className="text-muted-foreground tabular-nums">
          (as filed: {fact.value}, decimals {fact.decimals}, {fact.unit})
        </span>
      </p>
      <p>
        <code className="text-xs">{fact.concept}</code>, {period}
      </p>
      <p>
        <FilingLine filing={fact.filing} />
      </p>
    </li>
  );
}

function MetricView({ evidence }: { evidence: Schemas["MetricEvidence"] }) {
  const { metric, point } = evidence;
  return (
    <>
      <PageHeader title={`${metric.name}, ${evidence.ticker}, ${point.quarter}`}>
        <TextLink href={`/companies/${evidence.ticker}`}>{evidence.ticker}</TextLink>
      </PageHeader>
      <p className="text-3xl font-semibold tabular-nums" data-testid="value">
        {point.shown ?? stateLabel(point.state)}
      </p>
      {point.reason && <p>{point.reason}</p>}
      {!evidence.is_current && (
        <p role="note" className="rounded border p-3 text-sm">
          This value has been replaced since: an input was restated or its rule changed.
        </p>
      )}
      <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm">
        <dt className="text-muted-foreground">Calculated as</dt>
        <dd className="font-mono">{metric.formula}</dd>
        {point.value !== null && (
          <>
            <dt className="text-muted-foreground">Exact value</dt>
            <dd className="break-all tabular-nums">{point.value}</dd>
            <dt className="text-muted-foreground">Range from rounding in the filings</dt>
            <dd className="break-all tabular-nums">
              {point.value_low} to {point.value_high}
            </dd>
          </>
        )}
        <dt className="text-muted-foreground">Engine</dt>
        <dd>{evidence.engine_version}</dd>
      </dl>
      {evidence.inputs.map((input) => (
        <Card key={input.alias} size="sm">
          <CardHeader>
            <CardTitle>
              {input.concept}, {input.quarter}: {input.shown}
            </CardTitle>
            <CardDescription>
              <code>{input.alias}</code>{" "}
              <Tag>{input.source === "reported" ? "reported" : "calculated from two reports"}</Tag>
            </CardDescription>
          </CardHeader>
          <CardContent>
            <ul className="flex flex-col gap-3">
              {input.facts.map((fact) => (
                <Fact key={`${fact.role}/${fact.period_start}`} fact={fact} />
              ))}
            </ul>
          </CardContent>
        </Card>
      ))}
    </>
  );
}

export default async function Evidence({ params }: Props) {
  const { id } = await params;
  const evidence = await apiGetOr404("/api/v1/evidence/{evidence_id}", {
    path: { evidence_id: id },
  });
  if (evidence.metric) return <MetricView evidence={evidence.metric} />;
  if (evidence.hypothesis) {
    return (
      <>
        <PageHeader title={`Hypothesis event ${id}`} />
        <HypothesisCard hypothesis={evidence.hypothesis} />
      </>
    );
  }
  const filing = evidence.filing!;
  return (
    <>
      <PageHeader title={`${filing.form}, ${filing.ticker}`}>
        <TextLink href={`/companies/${filing.ticker}`}>{filing.ticker}</TextLink>
        {filing.period_end && `, period ended ${formatDate(filing.period_end)}`}
      </PageHeader>
      <p>
        <FilingLine filing={filing} />
      </p>
      <p>
        Facts: {filing.extraction}
        {filing.error && `. ${filing.error}`}
      </p>
    </>
  );
}
