import { Download } from "lucide-react";
import type { Metadata } from "next";

import { ClaimList, Notice, PageHeader, Panel, TextLink, datesInWords, formatDate } from "@/components/page";
import { apiGetOr404 } from "@/lib/api/client";

type Props = PageProps<"/briefings/[week]">;

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  return { title: `Briefing, week of ${formatDate((await params).week)}` };
}

export default async function Briefing({ params }: Props) {
  const { week } = await params;
  const briefing = await apiGetOr404("/api/v1/briefings/{week}", { path: { week } });
  const call = briefing.model_call;
  const news = briefing.sections.filter((section) => section.claims.length > 0);
  const quiet = briefing.sections.filter((section) => section.claims.length === 0);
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
        {briefing.is_provisional && "Provisional. "}
        {call === null
          ? "Generated from recorded figures under fixed rules, without the use of AI."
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
      {news.map((section) => (
        <Panel
          key={section.number}
          id={`section-${section.number}`}
          title={`${section.number}. ${section.title}`}
        >
          <ClaimList claims={section.claims} first={5} />
        </Panel>
      ))}
      {quiet.length > 0 && (
        <Panel title="No findings">
          <dl className="grid gap-x-8 text-sm @2xl:grid-cols-[17rem_1fr]">
            {quiet.map((section) => (
              <div key={section.number} id={`section-${section.number}`} className="contents">
                <dt className="font-medium">
                  {section.number}. {section.title}
                </dt>
                <dd className="max-w-[72ch] pb-3 text-muted-foreground">{section.empty_text}</dd>
              </div>
            ))}
          </dl>
        </Panel>
      )}
      <Panel
        title="What this briefing is based on"
        note={
          <>
            A fact is stated directly in a filing. A calculated value is derived from reported figures. An
            interpretation or hypothesis is a conclusion that is not stated in a filing. The{" "}
            <TextLink href="/guide#statements">guide</TextLink> defines the labels and evidence links.
          </>
        }
      >
        <ul className="flex max-w-[75ch] list-disc flex-col gap-1.5 pl-5 text-sm">
          <li>
            Published {formatDate(briefing.published_at)}, revision {briefing.revision}.
          </li>
          {briefing.is_provisional && (
            <li>
              <strong>Provisional.</strong> The rules for extracting figures are under review, or this software version has not been
              formally released. Figures are subject to change.
            </li>
          )}
          {briefing.basis.map((line) => (
            <li key={line}>{datesInWords(line)}</li>
          ))}
        </ul>
      </Panel>
    </>
  );
}
