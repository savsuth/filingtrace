import { ArrowUpRight } from "lucide-react";
import type { Metadata } from "next";

import { HypothesisCard } from "@/components/hypothesis";
import {
  CitedBy,
  Details,
  EXTRACTION,
  EvidenceLink,
  Limitations,
  PageHeader,
  Panel,
  Tag,
  TextLink,
  ValidationTag,
  validationReason,
  formatDate,
  formulaInWords,
  groupInWords,
  nameInWords,
  reasonInWords,
  stateLabel,
} from "@/components/page";
import { type Schemas, apiGetOr404 } from "@/lib/api/client";
import { MEASURES } from "@/lib/glossary";

type Props = PageProps<"/evidence/[id]">;

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  return { title: `Evidence ${(await params).id}` };
}

function FilingLine({ filing }: { filing: Schemas["Filing"] }) {
  return (
    <span>
      {filing.form} {filing.accession_no}, filed {formatDate(filing.accepted_at)}{" "}
      <EvidenceLink id={filing.evidence_id} />{" "}
      {filing.url ? (
        <a
          href={filing.url}
          rel="noreferrer"
          className="inline-flex items-center gap-0.5 font-medium underline decoration-ring/50 underline-offset-4 transition-colors hover:decoration-current"
        >
          Open at SEC <ArrowUpRight aria-hidden className="size-3.5" />
        </a>
      ) : (
        "Synthetic: there is no SEC page."
      )}
    </span>
  );
}

function Fact({ fact }: { fact: Schemas["SourceFact"] }) {
  const sign = { reported: "", minuend: "", subtrahend: "Minus " }[fact.role];
  const period = fact.period_start
    ? `${formatDate(fact.period_start)} to ${formatDate(fact.period_end)}`
    : `at ${formatDate(fact.period_end)}`;
  return (
    <li className="flex flex-col gap-1 border-t py-4 text-sm first:border-0 first:pt-0 last:pb-0" data-testid="source-fact">
      <p className="flex flex-wrap items-baseline gap-x-3">
        <strong className="text-base tabular-nums">
          {sign}
          {fact.shown}
        </strong>
        <span className="text-muted-foreground">{period}</span>
      </p>
      <p>
        <FilingLine filing={fact.filing} />
      </p>
      <p className="text-xs break-words text-muted-foreground">
        Filed as <code>{fact.concept}</code>: {fact.value} {fact.unit}, decimals {fact.decimals}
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

/** The value, on the ink band. */
function Value({ children }: { children: React.ReactNode }) {
  return (
    <p className="type-wide text-5xl leading-none font-bold tabular-nums md:text-6xl" data-testid="value">
      {children}
    </p>
  );
}

function MetricView({ evidence }: { evidence: Schemas["MetricEvidence"] }) {
  const { metric, point } = evidence;
  return (
    <>
      <PageHeader
        title={`${metric.name}, ${point.quarter}`}
        below={<Value>{point.shown ?? stateLabel(point.state)}</Value>}
      >
        <span className="flex flex-wrap gap-x-5 gap-y-1">
          <TextLink href={`/companies/${evidence.ticker}#${metric.key}`}>
            {evidence.ticker} : quarterly history
          </TextLink>
          {evidence.peer_groups.map((group) => (
            <TextLink
              key={group}
              href={`/peers?group=${group}&metric=${metric.key}&quarter=${point.calendar_quarter}`}
            >
              Compare with {groupInWords(group)}
            </TextLink>
          ))}
        </span>
      </PageHeader>
      <Limitations items={[...(point.reason ? [reasonInWords(point.reason)] : []), ...evidence.limitations]} />
      <div className="grid items-start gap-6 lg:grid-cols-[1fr_1.5fr]">
        <Panel title="Calculation">
          <Details>
            {MEASURES[metric.key] && (
              <>
                <dt>Meaning</dt>
                <dd>{MEASURES[metric.key]}</dd>
              </>
            )}
            <dt>Formula</dt>
            <dd className="first-letter:uppercase">{formulaInWords(metric.formula)}</dd>
            <dt>Period</dt>
            <dd>
              Fiscal {point.quarter}, ended {formatDate(point.period_end)}
            </dd>
            {evidence.validation && (
              <>
                <dt>Compared with filings</dt>
                <dd>
                  <ValidationTag validation={evidence.validation} />
                  <p className="pt-1.5 first-letter:uppercase">{validationReason(evidence.validation)}</p>
                </dd>
              </>
            )}
          </Details>
          <details className="text-sm">
            <summary className="cursor-pointer text-muted-foreground transition-colors hover:text-foreground">
              Precision
            </summary>
            <dl className="flex flex-col gap-2 pt-3 [&_dd]:break-all [&_dt]:text-muted-foreground">
              {point.value !== null && (
                <>
                  <dt>Exact value</dt>
                  <dd>{point.value}</dd>
                  <dt>Range, given rounding in the filings</dt>
                  <dd>
                    {point.value_low} to {point.value_high}
                  </dd>
                </>
              )}
              <dt>Engine</dt>
              <dd>{evidence.engine_version}</dd>
            </dl>
          </details>
        </Panel>
        {evidence.inputs.length > 0 && (
          <Panel title="Inputs">
            {evidence.inputs.map((input) => (
              <div key={input.alias} className="flex flex-col gap-3">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
                  <h3 className="font-semibold">
                    {input.concept}, {input.quarter}: {input.shown}
                  </h3>
                  <Tag>{input.source === "reported" ? "As reported" : "From two reports"}</Tag>
                  <ValidationTag validation={input.validation} />
                </div>
                <ul className="rounded-lg bg-muted px-4 py-3.5">
                  {input.facts.map((fact) => (
                    <Fact key={`${fact.role}/${fact.period_start}`} fact={fact} />
                  ))}
                </ul>
              </div>
            ))}
          </Panel>
        )}
      </div>
      <CitedBy citations={evidence.cited_by} />
    </>
  );
}

function CalculationView({ evidence }: { evidence: Schemas["CalculationEvidence"] }) {
  const { ticker, validation } = evidence;
  return (
    <>
      <PageHeader
        title={`${evidence.name}, ${evidence.quarter}`}
        below={<Value>{evidence.shown}</Value>}
      >
        <TextLink href={`/companies/${ticker}#history`}>{ticker} : quarterly history</TextLink>
      </PageHeader>
      {!evidence.is_current && <Limitations items={["One of the amounts was restated in a later filing, and this value has been superseded."]} />}
      <div className="grid items-start gap-6 lg:grid-cols-[1fr_1.5fr]">
        <Panel title="Calculation">
          <Details>
            <dt>Method</dt>
            <dd>
              The quarter is not reported separately in any filing. It is calculated as the first amount minus the second.
            </dd>
            <dt>Period</dt>
            <dd>
              {formatDate(evidence.period_start)} to {formatDate(evidence.period_end)}
            </dd>
            {validation && (
              <>
                <dt>Compared with filings</dt>
                <dd>
                  <ValidationTag validation={validation} />
                  <p className="pt-1.5 first-letter:uppercase">{validationReason(validation)}</p>
                </dd>
              </>
            )}
          </Details>
        </Panel>
        <Panel title="Inputs">
          <ul>
            {evidence.facts.map((fact) => (
              <Fact key={fact.role} fact={fact} />
            ))}
          </ul>
        </Panel>
      </div>
    </>
  );
}

function FactView({ evidence }: { evidence: Schemas["FactEvidence"] }) {
  const { fact, segment, ticker } = evidence;
  return (
    <>
      <PageHeader title={nameInWords(fact.concept)} below={<Value>{fact.shown}</Value>}>
        <TextLink href={`/companies/${ticker}`}>{ticker}</TextLink>
        {segment && `. Segment: ${nameInWords(segment)}`}
      </PageHeader>
      <Limitations items={evidence.limitations} />
      <Panel title="Source">
        <ul>
          <Fact fact={fact} />
        </ul>
      </Panel>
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
        <PageHeader title={`Hypothesis history, ${id}`} />
        <HypothesisCard hypothesis={evidence.hypothesis} open />
      </>
    );
  }
  if (evidence.calculation) return <CalculationView evidence={evidence.calculation} />;
  if (evidence.fact) return <FactView evidence={evidence.fact} />;
  const filing = evidence.filing!;
  return (
    <>
      <PageHeader title={`${filing.ticker} ${filing.form}`}>
        <TextLink href={`/companies/${filing.ticker}`}>{filing.ticker}</TextLink>
        {filing.period_end && `. Period ended ${formatDate(filing.period_end)}`}
      </PageHeader>
      <Panel title="Filing">
        <p>
          <FilingLine filing={filing} />
        </p>
        <Details>
          <dt>Figures read</dt>
          <dd>
            {EXTRACTION[filing.extraction]}
            {filing.error && `. ${filing.error}`}
          </dd>
        </Details>
      </Panel>
    </>
  );
}
