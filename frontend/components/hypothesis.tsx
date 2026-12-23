import { EvidenceLink, Tag, TextLink } from "@/components/page";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import type { Schemas } from "@/lib/api/client";

export function HypothesisCard({ hypothesis }: { hypothesis: Schemas["Hypothesis"] }) {
  return (
    <Card data-testid="hypothesis">
      <CardHeader>
        <CardTitle>{hypothesis.statement}</CardTitle>
        <CardDescription>
          <TextLink href={`/companies/${hypothesis.ticker}`}>{hypothesis.ticker}</TextLink>.{" "}
          {hypothesis.mechanism}
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <p>
          Status: <strong>{hypothesis.status}</strong>
        </p>
        <ol className="flex flex-col gap-1 text-sm">
          {hypothesis.events.toReversed().map((event) => (
            <li key={event.evidence_id} className="flex flex-wrap items-center gap-2">
              <Tag>{event.judgment ?? event.status}</Tag>
              {event.explanation}
              {event.metric_evidence_id && <EvidenceLink id={event.metric_evidence_id} />}
            </li>
          ))}
        </ol>
      </CardContent>
    </Card>
  );
}
