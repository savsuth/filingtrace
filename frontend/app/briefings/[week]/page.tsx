import { Download } from "lucide-react";
import type { Metadata } from "next";

import { ClaimList, Notice, PageHeader, Panel, datesInWords, formatDate } from "@/components/page";
import { apiGetOr404 } from "@/lib/api/client";

type Props = PageProps<"/briefings/[week]">;

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  return { title: `Briefing ${(await params).week}` };
}

export default async function Briefing({ params }: Props) {
  const { week } = await params;
  const briefing = await apiGetOr404("/api/v1/briefings/{week}", { path: { week } });
  const call = briefing.model_call;
  return (
    <>
      <PageHeader
        title={`Week of ${formatDate(briefing.week_start)}`}
        actions={
          <a
            href={`/briefings/${week}/download`}
            className="flex items-center gap-2 rounded-lg border border-ink-muted bg-ink px-4 py-2.5 font-medium transition-colors hover:bg-ink-foreground hover:text-ink"
          >
            <Download aria-hidden className="size-4" /> Download Markdown
          </a>
        }
      >
        Revision {briefing.revision}, published {formatDate(briefing.published_at)}.{" "}
        {call === null
          ? "Written from stored figures by fixed rules, without AI."
          : `Interpretations by ${call.model_returned} (prompt ${call.prompt_version}). ` +
            `The validator dropped ${briefing.dropped_claims} ${briefing.dropped_claims === 1 ? "claim" : "claims"}.`}
      </PageHeader>
      {call?.simulated && (
        <Notice warn>
          <p>
            <strong>Simulated model output.</strong> The interpretations come from a test double.
          </p>
        </Notice>
      )}
      {briefing.is_provisional && (
        <Notice>
          <p>
            <strong>Provisional.</strong> Some rules for reading filings are still under review, or
            the software build is not a verified release.
          </p>
        </Notice>
      )}
      {briefing.warnings.length > 0 && (
        <Notice warn>
          <strong>Incomplete evidence.</strong>
          <ul className="list-disc pl-5">
            {briefing.warnings.map((warning) => (
              <li key={warning}>{warning}</li>
            ))}
          </ul>
        </Notice>
      )}
      {briefing.sections.map((section) => (
        <Panel
          key={section.number}
          id={`section-${section.number}`}
          title={`${section.number}. ${section.title}`}
        >
          {section.claims.length > 0 ? (
            <ClaimList claims={section.claims} />
          ) : (
            <p className="text-muted-foreground">{section.empty_text}</p>
          )}
        </Panel>
      ))}
      {briefing.basis.length > 0 && (
        <Panel
          title="What this briefing rests on"
          note="A fact is stated by a filing. A calculated value is computed from filed values. An interpretation or hypothesis is an AI reading that no filing states."
        >
          <ul className="flex max-w-[75ch] list-disc flex-col gap-1.5 pl-5 text-sm">
            {briefing.basis.map((line) => (
              <li key={line}>{datesInWords(line)}</li>
            ))}
          </ul>
        </Panel>
      )}
    </>
  );
}
