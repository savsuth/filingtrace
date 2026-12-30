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
        Definitions, methods and labels used in the reports.
      </PageHeader>
      <div className="bleed page-grid sticky top-0 z-10 -mt-6 border-b bg-card">
        <SectionNav
          label="On this page"
          sections={[
            ["pages", "Overview"],
            ["statements", "Statements and evidence"],
            ["moves", "Significance of changes"],
            ["terms", "Terms"],
            ["figures", "Reported figures"],
            ["measures", "Measures"],
            ["labels", "Status labels"],
          ]}
        />
      </div>
      <Panel title="Overview" id="pages">
        <p className="max-w-[72ch]">
          Weekly Intel analyzes the quarterly and annual reports that companies file with the U.S. Securities and
          Exchange Commission (SEC). Financial figures are extracted from each filing, standard measures are
          calculated on the same basis for all companies, and material changes are reported. Each figure is linked
          to its source filing.
        </p>
        <ul className="flex max-w-[75ch] list-disc flex-col gap-1.5 pl-5 text-sm">
          <li><TextLink href="/briefings">Briefings</TextLink>: a weekly summary of new filings and the resulting changes.</li>
          <li><TextLink href="/intelligence">Intelligence</TextLink>: shared trends, differences between companies and potential risks.</li>
          <li><TextLink href="/peers">Peers</TextLink>: a comparison of financial measures across companies.</li>
          <li><TextLink href="/hypotheses">Hypotheses</TextLink>: predictions recorded in advance and tested against each new quarter.</li>
          <li><TextLink href="/coverage">Coverage</TextLink>: the availability and verification status of the figures.</li>
          <li><TextLink href="/#companies">Company pages</TextLink>: charts, quarterly history, segment results and a written report for each company.</li>
        </ul>
      </Panel>
      <Panel title="Statements and evidence" id="statements">
        <Terms
          items={[
            ["Fact", "Stated directly in a filing."],
            ["Calculated", "Derived from reported figures using a fixed formula."],
            ["Interpretation", "A conclusion drawn from the evidence that is not stated in a filing. It may prove incorrect."],
            ["Hypothesis", "A prediction to be confirmed or rejected by later filings."],
            ["Written by AI", "The statement was written by an AI model and cites the pages on which it is based."],
            ["Evidence links", "Each code links to its source: F denotes a filing, X a reported amount, C a quarterly amount derived from two reported amounts, M a calculated measure and H an entry in the history of a hypothesis."],
          ]}
        />
      </Panel>
      <Panel title="Significance of changes" id="moves">
        <ul className="flex max-w-[75ch] list-disc flex-col gap-1.5 pl-5 text-sm">
          <li>Each measure has a fixed threshold. Changes below the threshold are not reported as findings.</li>
          <li>A trend is described as shared only if at least three companies are comparable and at least two thirds of them moved in the same direction.</li>
          <li>Changes are calculated from unrounded figures and may differ by 0.1 from the rounded figures shown.</li>
          <li>Comparisons use the latest period reported by most companies. Risks are based on the most recent quarter of each company.</li>
        </ul>
      </Panel>
      <Panel title="Terms" id="terms">
        <Terms items={TERMS} />
      </Panel>
      <Panel title="Reported figures" id="figures" note="Taken directly from the filings.">
        <Groups groups={figures} />
      </Panel>
      <Panel
        title="Measures"
        id="measures"
        note="Calculated from the reported figures on the same basis for all companies. A negative growth rate represents a decrease."
      >
        <Groups groups={measures} />
      </Panel>
      <Panel title="Status labels" id="labels">
        <Groups
          groups={[
            ["Missing values", VALUE_STATES],
            ["Verification of figures", CHECK_MEANINGS],
            ["Hypothesis status", STATUS_MEANINGS],
          ]}
        />
      </Panel>
    </>
  );
}
