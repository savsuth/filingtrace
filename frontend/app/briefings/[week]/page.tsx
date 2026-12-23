import type { Metadata } from "next";

import { ClaimList, PageHeader, formatDate } from "@/components/page";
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
      <PageHeader title={`Week of ${formatDate(briefing.week_start)}`}>
        <p>
          Revision {briefing.revision}, published {formatDate(briefing.published_at)}.{" "}
          {call === null
            ? "Written by code from stored values; no language model was used."
            : `Interpretations by ${call.model_returned} (prompt ${call.prompt_version}); ` +
              `${briefing.dropped_claims} claims dropped by the validator.`}
        </p>
        <p>
          <a href={`/briefings/${week}/download`} className="underline underline-offset-4">
            Download as Markdown
          </a>
        </p>
      </PageHeader>
      {call?.simulated && (
        <p role="note" className="rounded border border-amber-500 bg-amber-100 p-3 text-sm text-amber-950">
          <strong>Simulated model output.</strong> The interpretations come from a test double.
        </p>
      )}
      {briefing.is_provisional && (
        <p role="note" className="rounded border p-3 text-sm">
          <strong>Provisional.</strong> Some extraction rules are not yet confirmed against real
          filings, or the build was not verified.
        </p>
      )}
      {briefing.warnings.length > 0 && (
        <div role="note" className="rounded border border-amber-500 bg-amber-100 p-3 text-sm text-amber-950">
          <strong>Incomplete evidence.</strong>
          <ul className="list-disc pl-5">
            {briefing.warnings.map((warning) => (
              <li key={warning}>{warning}</li>
            ))}
          </ul>
        </div>
      )}
      {briefing.sections.map((section) => (
        <section key={section.number} id={`section-${section.number}`} className="flex flex-col gap-3">
          <h2 className="border-b pb-1 text-lg font-semibold">
            {section.number}. {section.title}
          </h2>
          {section.claims.length > 0 ? (
            <ClaimList claims={section.claims} />
          ) : (
            <p className="text-muted-foreground">{section.empty_text}</p>
          )}
        </section>
      ))}
      {briefing.basis.length > 0 && (
        <section className="flex flex-col gap-3">
          <h2 className="border-b pb-1 text-lg font-semibold">What this briefing rests on</h2>
          <ul className="flex list-disc flex-col gap-1 pl-5 text-sm">
            {briefing.basis.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
          <p className="text-sm text-muted-foreground">
            A fact is stated by a filing. A calculated value is computed by code from filed values.
            An interpretation or hypothesis is a model&apos;s reading that no filing states.
          </p>
        </section>
      )}
    </>
  );
}
