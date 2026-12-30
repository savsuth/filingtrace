import { CitedBy, Details, EvidenceLink, Panel, Tag, TextLink, formatDate } from "@/components/page";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import type { Schemas } from "@/lib/api/client";

type Event = Schemas["HypothesisEvent"];

const STATUS: Record<string, string> = {
  emerging: "Not yet tested",
  strengthening: "Strengthening",
  supported: "Supported",
  confirmed: "Confirmed",
  weakening: "Weakening",
  unsupported: "Not supported",
  reversed: "Reversed",
  rejected: "Rejected",
  inconclusive: "Inconclusive",
};

export function statusInWords(status: string) {
  return STATUS[status] ?? status;
}

const KINDS: Record<NonNullable<Event["kind"]>, string> = {
  opened: "recorded",
  test: "test",
  background: "background",
  indicator: "indicator",
  withdrawn: "withdrawn",
  deadline: "deadline",
};

function Bearings({ items }: { items: Schemas["Bearing"][] }) {
  if (items.length === 0) return "None";
  return (
    <ul className="flex flex-col gap-1.5">
      {items.map((item) => (
        <li key={item.evidence} className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
          <span>
            {item.text}
            {item.kind === "background" && " This figure was reported before the hypothesis was recorded and is not counted."}
          </span>
          <EvidenceLink id={item.evidence} />
        </li>
      ))}
    </ul>
  );
}

/** What resolves the hypothesis, fixed when it was written down. */
function Resolution({ hypothesis }: { hypothesis: Schemas["Hypothesis"] }) {
  const last = hypothesis.events[hypothesis.events.length - 1];
  return (
    <Details>
      <dt>Status</dt>
      <dd>
        <strong data-testid="status">{statusInWords(hypothesis.status)}</strong>
        {hypothesis.confidence && `, ${hypothesis.confidence} confidence`}
      </dd>
      <dt>Quarterly test</dt>
      <dd>{hypothesis.test}</dd>
      {hypothesis.confirm_after !== null && last.supporting !== null && (
        <>
          <dt>Evidence to date</dt>
          <dd>
            {last.supporting} of {hypothesis.confirm_after} quarters required to confirm,{" "}
            {last.contradicting} of {hypothesis.reject_after} required to reject, {last.neutral}{" "}
            neutral
          </dd>
        </>
      )}
      <dt>Supporting evidence</dt>
      <dd>
        <Bearings items={hypothesis.supporting} />
      </dd>
      <dt>Contradicting evidence</dt>
      <dd>
        <Bearings items={hypothesis.contradicting} />
      </dd>
      {hypothesis.strengthened_by && (
        <>
          <dt>Condition for confirmation</dt>
          <dd>{hypothesis.strengthened_by}</dd>
        </>
      )}
      {hypothesis.invalidated_by && (
        <>
          <dt>Condition for rejection</dt>
          <dd>{hypothesis.invalidated_by}</dd>
        </>
      )}
      {hypothesis.next_observation && (
        <>
          <dt>Next test</dt>
          <dd>{hypothesis.next_observation}</dd>
        </>
      )}
      {hypothesis.identified_on && hypothesis.resolve_by && (
        <>
          <dt>Time limit</dt>
          <dd>
            Recorded {formatDate(hypothesis.identified_on)}. Only quarters ending by{" "}
            {formatDate(hypothesis.resolve_by)} are counted.
          </dd>
        </>
      )}
      {hypothesis.indicators.map((indicator) => (
        <div key={indicator} className="contents">
          <dt>Secondary indicator</dt>
          <dd>{indicator}. It affects the confidence level but not the status.</dd>
        </div>
      ))}
    </Details>
  );
}

/** Events stored in an earlier format have a judgment at most, and no kind. */
function Verdict({ event }: { event: Event }) {
  if (event.kind === null || event.kind === "test") {
    return <Tag>{event.judgment ?? statusInWords(event.status)}</Tag>;
  }
  return (
    <>
      <Tag>{event.judgment ?? KINDS[event.kind]}</Tag>
      {event.judgment && <p className="pt-1 text-xs text-muted-foreground">{KINDS[event.kind]}</p>}
    </>
  );
}

/** Newest first. Background is often recorded after the hypothesis but was known before it. */
function newestFirst(events: Event[]) {
  return events.toReversed().toSorted((a, b) => (b.observed_at ?? "").localeCompare(a.observed_at ?? ""));
}

function History({ events }: { events: Event[] }) {
  return (
    <Table>
      <thead>
        <TableRow>
          <TableHead>Date reported</TableHead>
          <TableHead>Observation</TableHead>
          <TableHead>Verdict</TableHead>
          <TableHead>Resulting status</TableHead>
          <TableHead>Evidence</TableHead>
        </TableRow>
      </thead>
      <tbody>
        {newestFirst(events).map((event, index, all) => (
          <TableRow key={event.evidence_id} id={event.evidence_id} data-testid="hypothesis-event">
            <TableCell>{event.observed_at && formatDate(event.observed_at)}</TableCell>
            <TableCell className="whitespace-normal">{event.explanation}</TableCell>
            <TableCell>
              <Verdict event={event} />
            </TableCell>
            <TableCell className="whitespace-normal">
              {event.from_status && event.from_status !== event.status && `${statusInWords(event.from_status)} to `}
              <strong>{statusInWords(event.status)}</strong>
              {event.reason && event.reason !== all[index - 1]?.reason && <p className="text-xs text-muted-foreground">{event.reason}</p>}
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
    <>
      <Panel
        data-testid="hypothesis"
        id={hypothesis.slug}
        title={hypothesis.statement}
        actions={<Tag>{statusInWords(hypothesis.status)}</Tag>}
        note={
          <>
            <strong className="font-medium text-foreground">Prediction</strong> about{" "}
            <TextLink href={`/companies/${hypothesis.ticker}`}>{hypothesis.ticker}</TextLink>.{" "}
            {hypothesis.mechanism} <TextLink href={metric}>View the measure</TextLink>.
          </>
        }
      >
        <Resolution hypothesis={hypothesis} />
        <details open={open}>
          <summary className="cursor-pointer pb-3 text-sm text-muted-foreground transition-colors hover:text-foreground">
            History, newest first ({hypothesis.events.length})
          </summary>
          <History events={hypothesis.events} />
        </details>
      </Panel>
      {open && <CitedBy citations={hypothesis.cited_by} />}
    </>
  );
}
