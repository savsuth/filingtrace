import type { Metadata } from "next";

import { SectionNav } from "@/components/nav";
import { PageHeader, Panel, TextLink } from "@/components/page";
import { apiGet } from "@/lib/api/client";
import {
  CHECK_MEANINGS,
  FIGURES,
  FIGURE_GROUPS,
  MEASURES,
  MEASURE_GROUPS,
  STATUS_MEANINGS,
  TERMS,
  VALUE_STATES,
} from "@/lib/glossary";

export const metadata: Metadata = { title: "Guide" };

type Items = [term: string, meaning: string][];

/** Terms under headings, so that a long list can be scanned. */
function Groups({ groups }: { groups: [title: string, items: Items][] }) {
  return groups.map(([title, items]) => (
    <div key={title} className="@container flex flex-col gap-3">
      <h3 className="font-semibold">{title}</h3>
      <Terms items={items} />
    </div>
  ));
}

function Terms({ items }: { items: Items }) {
  return (
    <dl className="grid gap-x-8 text-sm @2xl:grid-cols-[17rem_1fr]">
      {items.map(([term, meaning]) => (
        <div key={term} className="contents">
          <dt className="border-t pt-3 font-medium @2xl:pb-3">{term}</dt>
          <dd className="max-w-[72ch] pt-0.5 pb-3 text-muted-foreground @2xl:border-t @2xl:pt-3">{meaning}</dd>
        </div>
      ))}
    </dl>
  );
}

export default async function Guide() {
  const metrics = await apiGet("/api/v1/metrics");
  const measures = MEASURE_GROUPS.map(([category, title]): [string, Items] => [
    title,
    metrics.flatMap(({ key, name, category: own }): Items =>
      own === category && MEASURES[key] ? [[name, MEASURES[key]]] : [],
    ),
  ]);
  const grouped = new Set(FIGURE_GROUPS.flatMap(([, keys]) => keys));
  const figures: [string, Items][] = [
    ...FIGURE_GROUPS.map(([title, keys]): [string, Items] => [title, keys.map((key) => FIGURES[key])]),
    ["Shares", Object.keys(FIGURES).filter((key) => !grouped.has(key)).map((key) => FIGURES[key])],
  ];
  return (
    <>
      <PageHeader title="Guide">
        What this site shows, how to read it, and what its words mean.
      </PageHeader>
      <div className="bleed page-grid sticky top-0 z-10 -mt-6 border-b bg-card">
        <SectionNav
          label="On this page"
          sections={[
            ["pages", "The pages"],
            ["statements", "Statements and evidence"],
            ["moves", "What counts as a move"],
            ["terms", "Terms"],
            ["figures", "Reported figures"],
            ["measures", "Measures"],
            ["labels", "Status labels"],
          ]}
        />
      </div>
      <Panel title="The pages" id="pages">
        <p className="max-w-[72ch]">
          Weekly Intel reads the quarterly and annual reports that companies file with the SEC. It
          takes the figures from them, calculates the same measures for every company, and says what
          changed. Every number links to the filing it came from.
        </p>
        <ul className="flex max-w-[75ch] list-disc flex-col gap-1.5 pl-5 text-sm">
          <li><TextLink href="/briefings">Briefings</TextLink>: what the reports filed in one week changed.</li>
          <li><TextLink href="/intelligence">Intelligence</TextLink>: what the companies have in common, where they differ, and which figures deserve a second look.</li>
          <li><TextLink href="/peers">Peers</TextLink>: the figures side by side, one measure at a time or all at once.</li>
          <li><TextLink href="/hypotheses">Hypotheses</TextLink>: predictions written down in advance and tested each quarter.</li>
          <li><TextLink href="/coverage">Coverage</TextLink>: which figures are on record, which are missing, and how far they were checked.</li>
          <li><TextLink href="/#companies">Company pages</TextLink>: charts, history, segments and a written report for each company.</li>
        </ul>
      </Panel>
      <Panel title="Statements and evidence" id="statements">
        <Terms
          items={[
            ["Fact", "A filing states it."],
            ["Calculated", "Worked out from figures in the filings with a fixed formula."],
            ["Interpretation", "A reading of the figures that no filing states. It can be wrong."],
            ["Hypothesis", "A prediction that later reports will confirm or reject."],
            ["Written by AI", "The sentence was written by an AI model. It cites the pages it is based on."],
            ["Evidence links", "The small codes lead to the source. F is a filing, X an amount in a filing, C a quarter worked out from two filed amounts, M a calculated measure, and H a step in the history of a hypothesis."],
          ]}
        />
      </Panel>
      <Panel title="What counts as a move" id="moves">
        <ul className="flex max-w-[75ch] list-disc flex-col gap-1.5 pl-5 text-sm">
          <li>Each measure has a fixed limit. Smaller changes are not mentioned.</li>
          <li>A move counts as shared only if at least three companies can be compared and two thirds of them made it.</li>
          <li>Changes are calculated before rounding, so they can differ by 0.1 from the rounded figures beside them.</li>
          <li>Comparisons use the latest period that most companies have reported. Risks use the newest quarter of the company itself.</li>
        </ul>
      </Panel>
      <Panel title="Terms" id="terms">
        <Terms items={TERMS} />
      </Panel>
      <Panel title="Reported figures" id="figures" note="Taken from the filings.">
        <Groups groups={figures} />
      </Panel>
      <Panel
        title="Measures"
        id="measures"
        note="Calculated from the reported figures, the same way for every company. Negative growth is a fall."
      >
        <Groups groups={measures} />
      </Panel>
      <Panel title="Status labels" id="labels">
        <Groups
          groups={[
            ["When a value is missing", VALUE_STATES],
            ["How far a figure was checked", CHECK_MEANINGS],
            ["Where a hypothesis stands", STATUS_MEANINGS],
          ]}
        />
      </Panel>
    </>
  );
}
