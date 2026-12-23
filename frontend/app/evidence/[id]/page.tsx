import type { Metadata } from "next";

import { HypothesisCard } from "@/components/hypothesis";
import {
  CitedBy,
  EvidenceLink,
  Limitations,
  PageHeader,
  Tag,
  TextLink,
  ValidationTag,
  formatDate,
  stateLabel,
} from "@/components/page";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { type Schemas, apiGetOr404 } from "@/lib/api/client";

type Props = PageProps<"/evidence/[id]">;

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  return { title: `Evidence ${(await params).id}` };
}

function FilingLine({ filing }: { filing: Schemas["Filing"] }) {
  return (
    <span>
      {filing.form} {filing.accession_no}, accepted {formatDate(filing.accepted_at)}{" "}
      <EvidenceLink id={filing.evidence_id} />.{" "}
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
      {fact.original && (
        <p data-testid="restated">
          <strong>Restated.</strong> First reported as {fact.original.shown} in{" "}
          <FilingLine filing={fact.original.filing} />
        </p>
      )}
    </li>
  );
}

function MetricView({ evidence }: { evidence: Schemas["MetricEvidence"] }) {
  const { metric, point } = evidence;
  return (
    <>
      <PageHeader title={`${metric.name}, ${evidence.ticker}, ${point.quarter}`}>
        <TextLink href={`/companies/${evidence.ticker}#${metric.key}`}>
          {evidence.ticker} over time
        </TextLink>
        {evidence.peer_groups.map((group) => (
          <span key={group}>
            {" "}
            &middot;{" "}
            <TextLink
              href={`/peers?group=${group}&metric=${metric.key}&quarter=${point.calendar_quarter}`}
            >
              compare with {group.replaceAll("_", " ")}
            </TextLink>
          </span>
        ))}
      </PageHeader>
      <p className="text-3xl font-semibold tabular-nums" data-testid="value">
        {point.shown ?? stateLabel(point.state)}
      </p>
      {point.reason && <p>{point.reason}</p>}
      <Limitations items={evidence.limitations} />
      <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm">
        <dt className="text-muted-foreground">Period</dt>
        <dd>
          Fiscal {point.quarter}, ended {formatDate(point.period_end)}
        </dd>
        {evidence.validation && (
          <>
            <dt className="text-muted-foreground">Checked by a person</dt>
            <dd>
              <ValidationTag validation={evidence.validation} /> {evidence.validation.reason}
            </dd>
          </>
        )}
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
              <Tag>{input.source === "reported" ? "reported" : "calculated from two reports"}</Tag>{" "}
              <ValidationTag validation={input.validation} />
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
      <CitedBy citations={evidence.cited_by} />
    </>
  );
}

function FactView({ evidence }: { evidence: Schemas["FactEvidence"] }) {
  const { fact, segment, ticker } = evidence;
  return (
    <>
      <PageHeader title={`${fact.concept}, ${ticker}`}>
        <TextLink href={`/companies/${ticker}`}>{ticker}</TextLink>
        {segment && `. Segment: ${segment}`}
      </PageHeader>
      <p className="text-3xl font-semibold tabular-nums" data-testid="value">
        {fact.shown}
      </p>
      <Limitations items={evidence.limitations} />
      <ul>
        <Fact fact={fact} />
      </ul>
      <CitedBy citations={evidence.cited_by} />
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
        <HypothesisCard hypothesis={evidence.hypothesis} open />
      </>
    );
  }
  if (evidence.fact) return <FactView evidence={evidence.fact} />;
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
