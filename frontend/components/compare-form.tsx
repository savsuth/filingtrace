"use client";
// What the Peers page compares: a named group or the companies the reader ticks, on one measure.
import { useState } from "react";

import { Button } from "@/components/ui/button";

const SELECT =
  "h-10 max-w-full rounded-lg border border-input bg-card px-3 font-normal transition-colors hover:border-ring";

export type Option = { value: string; label: string };

/** A plain form: the choice is in the page's address, so it can be shared and kept. */
export function CompareForm({
  groups,
  measures,
  companies,
  group,
  measure,
  tickers,
}: {
  groups: (Option & { tickers: string[] })[];
  measures: Option[];
  companies: Option[];
  /** Null when the reader ticked companies. */
  group: string | null;
  measure: string;
  tickers: string[];
}) {
  const [slug, setSlug] = useState(group);
  const [ticked, setTicked] = useState(new Set(tickers));
  const choose = (value: string) => {
    setSlug(value);
    setTicked(new Set(groups.find((g) => g.value === value)?.tickers));
  };
  const tick = (ticker: string) => {
    const next = new Set(ticked);
    if (!next.delete(ticker)) next.add(ticker);
    setTicked(next);
    // The same companies as a group are that group.
    const same = groups.find((g) => g.tickers.length === next.size && g.tickers.every((t) => next.has(t)));
    setSlug(same?.value ?? null);
  };
  const tooFew = slug === null && ticked.size < 2;
  return (
    <form className="flex flex-col gap-4">
      <div className="flex flex-wrap items-end gap-3">
        <label className="flex min-w-0 flex-col gap-1.5 text-sm font-medium">
          Group
          <select
            name={slug === null ? undefined : "group"}
            value={slug ?? ""}
            onChange={(event) => choose(event.target.value)}
            className={SELECT}
          >
            {slug === null && <option value="">Selected companies</option>}
            {groups.map(({ value, label }) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <label className="flex min-w-0 flex-col gap-1.5 text-sm font-medium">
          Measure
          <select name="metric" defaultValue={measure} className={SELECT}>
            {measures.map(({ value, label }) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <Button type="submit" disabled={tooFew} className="h-10 px-5">
          Compare
        </Button>
      </div>
      <fieldset className="flex flex-col gap-1.5">
        <legend className="mb-1.5 text-sm font-medium">Companies</legend>
        <div className="flex max-h-48 flex-wrap gap-x-5 gap-y-2 overflow-y-auto">
          {companies.map(({ value, label }) => (
            <label key={value} className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                name={slug === null ? "company" : undefined}
                value={value}
                checked={ticked.has(value)}
                onChange={() => tick(value)}
                className="size-4 accent-primary"
              />
              {label}
            </label>
          ))}
        </div>
        <p role="status" className="text-sm text-muted-foreground empty:hidden">
          {tooFew && "At least two companies are required for a comparison."}
        </p>
      </fieldset>
    </form>
  );
}
