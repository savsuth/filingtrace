// What a company reported, quarter by quarter, in dollars.
import Link from "next/link";

import { QuarterBarChart } from "@/components/charts/quarter-bar-chart";
import { Panel, shortAmount, withSign } from "@/components/page";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import type { Schemas } from "@/lib/api/client";
import { cn } from "@/lib/utils";

type Figures = Schemas["FigureSeries"][];
type Metrics = Schemas["MetricSeries"][];

// A figure or a metric, and the metric that says how it moved.
const TILES: { key: string; note: string; change?: string }[] = [
  { key: "revenue", note: "year over year", change: "revenue_growth_yoy" },
  { key: "operating_income", note: "year over year", change: "operating_income_growth_yoy" },
  { key: "net_income", note: "year over year", change: "net_income_growth_yoy" },
  { key: "gross_margin", note: "of revenue" },
  { key: "operating_margin", note: "of revenue" },
  { key: "free_cash_flow", note: "for the quarter" },
];

const CHARTS = ["revenue", "gross_profit", "operating_income", "net_income"];

const ROWS: [string, string[]][] = [
  [
    "Income statement",
    [
      "revenue",
      "cost_of_revenue",
      "gross_profit",
      "research_and_development",
      "operating_expenses",
      "operating_income",
      "net_income",
      "eps_diluted",
      "net_interest_income",
      "noninterest_expense",
      "credit_loss_provision",
    ],
  ],
  ["Cash flow", ["operating_cash_flow", "capital_expenditure"]],
  [
    "Balance sheet, quarter end",
    [
      "cash_and_equivalents",
      "receivables",
      "inventory",
      "current_assets",
      "total_assets",
      "deposits",
      "current_liabilities",
      "debt_current",
      "long_term_debt",
      "stockholders_equity",
    ],
  ],
];

function Value({ point }: { point: { shown: string | null; evidence_id: string } }) {
  return (
    <Link href={`/evidence/${point.evidence_id}`} className="tabular-nums decoration-1 underline-offset-4 hover:underline">
      {point.shown && shortAmount(point.shown)}
    </Link>
  );
}

function latestQuarter(figures: Figures) {
  return figures.find((f) => f.key === "revenue")?.points.at(-1)?.quarter;
}

/** The latest quarter at a glance, on the ink band. Every number leads to its evidence. */
export function Snapshot({ figures, metrics }: { figures: Figures; metrics: Metrics }) {
  const quarter = latestQuarter(figures);
  if (!quarter) return null;
  const at = (key: string) =>
    figures.find((f) => f.key === key)?.points.find((p) => p.quarter === quarter) ??
    metrics
      .find((m) => m.metric.key === key)
      ?.points.find((p) => p.quarter === quarter && p.shown !== null);
  const nameOf = (key: string) =>
    figures.find((f) => f.key === key)?.name ??
    metrics.find((m) => m.metric.key === key)?.metric.name;
  return (
    <dl
      data-testid="snapshot"
      className="grid grid-cols-2 gap-x-6 gap-y-5 border-t border-ink-line pt-6 sm:grid-cols-3 lg:grid-cols-6"
    >
      {TILES.map(({ key, note, change }) => {
        const point = at(key);
        if (!point) return null;
        const moved = change ? at(change) : undefined;
        return (
          <div key={key} className="flex flex-col gap-0.5">
            <dt className="text-sm text-ink-muted">{nameOf(key)}</dt>
            <dd className="type-wide text-2xl font-semibold md:text-3xl">
              <Value point={point} />
            </dd>
            <dd className="text-xs text-ink-muted">
              {moved ? (
                <>
                  <Value point={{ ...moved, shown: moved.shown && withSign(moved.shown) }} /> {note}
                </>
              ) : (
                !change && note
              )}
            </dd>
          </div>
        );
      })}
    </dl>
  );
}

function FigureChart({ series, lead = false }: { series: Figures[number]; lead?: boolean }) {
  const latest = series.points.at(-1)!;
  return (
    <figure className="flex flex-col gap-2">
      <figcaption className="flex items-baseline justify-between gap-3">
        <span className={lead ? "font-semibold" : "text-sm font-semibold"}>{series.name}</span>
        <span className="text-sm text-muted-foreground">
          <strong className="font-semibold text-foreground tabular-nums">
            {shortAmount(latest.shown)}
          </strong>{" "}
          in {latest.quarter}
        </span>
      </figcaption>
      <QuarterBarChart
        name={series.name}
        points={series.points}
        className={lead ? "h-64 lg:h-full lg:min-h-96" : "h-32"}
      />
    </figure>
  );
}

/** Revenue large, and beside it what was left of it at each step down. */
export function FinancialCharts({ figures }: { figures: Figures }) {
  const [lead, ...others] = CHARTS.flatMap((key) => figures.find((f) => f.key === key) ?? []);
  if (!lead) return null;
  return (
    <Panel title="Revenue and profit" id="performance" data-testid="performance">
      <div className={cn("grid gap-8", others.length > 0 && "lg:grid-cols-[1.7fr_1fr]")}>
        <div className="grid lg:[&>figure]:h-full lg:[&>figure]:grid lg:[&>figure]:grid-rows-[auto_1fr]">
          <FigureChart series={lead} lead />
        </div>
        <div className="flex flex-col gap-5">
          {others.map((series) => (
            <FigureChart key={series.key} series={series} />
          ))}
        </div>
      </div>
    </Panel>
  );
}

export function FinancialHistory({ figures }: { figures: Figures }) {
  // Newest first. The quarters of the income statement: a balance can also be known for an earlier day.
  const quarters = figures.find((f) => f.key === "revenue")?.points.map((p) => p.quarter).toReversed() ?? [];
  if (quarters.length === 0) return null;
  const cell = (index: number) => cn("text-right", index === 0 && "bg-accent font-semibold");
  return (
    <Panel
      title="Quarterly history"
      note="U.S. dollars, newest quarter first: B for billions, M for millions. Select any figure to see its source. A dash means no value is on record."
      id="history"
      data-testid="history"
    >
      <Table className="text-[0.8125rem] [&_td]:whitespace-nowrap [&_tr>*:first-child]:sticky [&_tr>*:first-child]:left-0 [&_tr>*:first-child]:bg-card">
        <thead>
          <TableRow className="hover:bg-transparent">
            <TableHead className="pl-0">
              <span className="sr-only">Figure</span>
            </TableHead>
            {quarters.map((quarter, index) => (
              <TableHead
                key={quarter}
                className={cn(cell(index), "pt-2", index === 0 && "rounded-t-md text-foreground")}
              >
                {quarter}
              </TableHead>
            ))}
          </TableRow>
        </thead>
        {ROWS.map(([title, keys]) => {
          const rows = keys.flatMap((key) => figures.find((f) => f.key === key) ?? []);
          if (rows.length === 0) return null;
          return (
            <tbody key={title}>
              <TableRow className="hover:bg-transparent">
                <th scope="rowgroup" className="pt-6 pb-2 text-left font-semibold whitespace-nowrap">
                  {title}
                </th>
                {quarters.map((quarter, index) => (
                  <td key={quarter} className={cell(index)} />
                ))}
              </TableRow>
              {rows.map((series) => (
                <TableRow key={series.key}>
                  <TableCell className="pl-0">{series.name}</TableCell>
                  {quarters.map((quarter, index) => {
                    const point = series.points.find((p) => p.quarter === quarter);
                    return (
                      <TableCell key={quarter} className={cell(index)}>
                        {point ? (
                          <Value point={point} />
                        ) : (
                          <span aria-label="Not reported" className="text-muted-foreground">
                            {"\u2013"}
                          </span>
                        )}
                      </TableCell>
                    );
                  })}
                </TableRow>
              ))}
            </tbody>
          );
        })}
      </Table>
    </Panel>
  );
}
