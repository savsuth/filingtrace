import { CitedBy, EvidenceLink, Tag, TextLink, formatDate } from "@/components/page";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import type { Schemas } from "@/lib/api/client";

type Event = Schemas["HypothesisEvent"];

const KINDS: Record<NonNullable<Event["kind"]>, string> = {
  opened: "written down",
  test: "test",
  background: "known before",
  indicator: "indicator",
  withdrawn: "withdrawn",
  deadline: "deadline",
};

/** What resolves the hypothesis, fixed when it was written down. */
function Resolution({ hypothesis }: { hypothesis: Schemas["Hypothesis"] }) {
  const last = hypothesis.events[hypothesis.events.length - 1];
  return (
    <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm">
      <dt className="text-muted-foreground">Status</dt>
      <dd>
        <strong data-testid="status">{hypothesis.status}</strong>
        {hypothesis.confidence && `, ${hypothesis.confidence} confidence`}
      </dd>
      <dt className="text-muted-foreground">Test, each quarter</dt>
      <dd>{hypothesis.test}</dd>
      {hypothesis.confirm_after !== null && last.supporting !== null && (
        <>
          <dt className="text-muted-foreground">Evidence so far</dt>
          <dd>
            {last.supporting} of {hypothesis.confirm_after} quarters that would confirm it,{" "}
            {last.contradicting} of {hypothesis.reject_after} that would reject it, {last.neutral}{" "}
            undecided
          </dd>
        </>
      )}
      {hypothesis.identified_on && hypothesis.resolve_by && (
        <>
          <dt className="text-muted-foreground">Horizon</dt>
          <dd>
            Written down {formatDate(hypothesis.identified_on)}. Quarters ending by{" "}
            {formatDate(hypothesis.resolve_by)} count.
          </dd>
        </>
      )}
      {hypothesis.indicators.map((indicator) => (
        <div key={indicator} className="contents">
          <dt className="text-muted-foreground">Also watched</dt>
          <dd>{indicator}. It moves confidence, never the status.</dd>
        </div>
      ))}
    </dl>
  );
}

/** Events stored in an earlier format have a judgment at most, and no kind. */
function Verdict({ event }: { event: Event }) {
  if (event.kind === null || event.kind === "test") {
    return <Tag>{event.judgment ?? event.status}</Tag>;
  }
  return (
    <>
      <Tag>{KINDS[event.kind]}</Tag>
      {event.judgment && ` ${event.judgment}`}
    </>
  );
}

function History({ events }: { events: Event[] }) {
  return (
    <Table>
      <thead>
        <TableRow>
          <TableHead>Known since</TableHead>
          <TableHead>Observation</TableHead>
          <TableHead>Verdict</TableHead>
          <TableHead>Status after it</TableHead>
          <TableHead>Evidence</TableHead>
        </TableRow>
      </thead>
      <tbody>
        {events.toReversed().map((event) => (
          <TableRow key={event.evidence_id} id={event.evidence_id} data-testid="hypothesis-event">
            <TableCell>{event.observed_at && formatDate(event.observed_at)}</TableCell>
            <TableCell className="whitespace-normal">{event.explanation}</TableCell>
            <TableCell>
              <Verdict event={event} />
            </TableCell>
            <TableCell className="whitespace-normal">
              {event.from_status && event.from_status !== event.status && `${event.from_status} to `}
              <strong>{event.status}</strong>
              {event.reason && <p className="text-xs text-muted-foreground">{event.reason}</p>}
            </TableCell>
            <TableCell>
              <span className="flex flex-wrap gap-1">
                {event.metric_evidence_id && <EvidenceLink id={event.metric_evidence_id} />}
                {event.filing_ids.map((id) => (
                  <EvidenceLink key={id} id={id} />
                ))}
              </span>
            </TableCell>
          </TableRow>
        ))}
      </tbody>
    </Table>
  );
}

export function HypothesisCard({
  hypothesis,
  open = false,
}: {
  hypothesis: Schemas["Hypothesis"];
  open?: boolean;
}) {
  const metric = `/companies/${hypothesis.ticker}#${hypothesis.metric_key}`;
  return (
    <Card data-testid="hypothesis" id={hypothesis.slug}>
      <CardHeader>
        <CardTitle>{hypothesis.statement}</CardTitle>
        <CardDescription>
          <TextLink href={`/companies/${hypothesis.ticker}`}>{hypothesis.ticker}</TextLink>.{" "}
          {hypothesis.mechanism} <TextLink href={metric}>See the metric</TextLink>.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <Resolution hypothesis={hypothesis} />
        <details open={open}>
          <summary className="cursor-pointer text-sm text-muted-foreground">
            History, newest first ({hypothesis.events.length})
          </summary>
          <History events={hypothesis.events} />
        </details>
        {open && <CitedBy citations={hypothesis.cited_by} />}
      </CardContent>
    </Card>
  );
}
