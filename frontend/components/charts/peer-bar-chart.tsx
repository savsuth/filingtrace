"use client";

// One metric across a peer group: one hue, since the companies are named on the axis.
import { Bar, BarChart, LabelList, ReferenceLine, XAxis, YAxis } from "recharts";

import { ChartNote } from "@/components/charts/metric-line-chart";
import { type ChartConfig, ChartContainer, ChartTooltip } from "@/components/ui/chart";
import type { Schemas } from "@/lib/api/client";

const config = { value: { color: "var(--chart-1)" } } satisfies ChartConfig;

export function PeerBarChart({ comparison }: { comparison: Schemas["PeerComparison"] }) {
  const data = comparison.rows.flatMap((row) =>
    row.ranked && row.point?.value ? [{ ticker: row.ticker, name: row.name, value: Number(row.point.value), shown: row.point.shown }] : [],
  );
  if (data.length === 0) return null;
  // The value of a bar that runs left stands between it and the tickers.
  const left = data.some((row) => row.value < 0) ? 56 : 0;
  return (
    <ChartContainer
      config={config}
      className="aspect-auto w-full"
      style={{ height: data.length * 36 + 32 }}
      aria-label={`${comparison.metric.name} by company`}
    >
      <BarChart data={data} layout="vertical" margin={{ top: 24, right: 72 }}>
        <YAxis dataKey="ticker" type="category" tickLine={false} axisLine={false} width={64} />
        <XAxis type="number" hide padding={{ left }} domain={[(min: number) => Math.min(0, min), "auto"]} />
        <ChartTooltip
          cursor={{ fill: "var(--muted)" }}
          content={({ active, payload }) => {
            const row = payload?.[0]?.payload as (typeof data)[number] | undefined;
            if (!active || !row) return null;
            return <ChartNote title={row.name} shown={row.shown} />;
          }}
        />
        <Bar
          dataKey="value"
          fill="var(--color-value)"
          radius={[0, 4, 4, 0]}
          maxBarSize={20}
          isAnimationActive={false}
        >
          {/* Ringed in the card's color, so that the median line does not cross the digits. */}
          <LabelList
            dataKey="shown"
            position="right"
            className="fill-foreground"
            stroke="var(--card)"
            strokeWidth={8}
            style={{ paintOrder: "stroke" }}
          />
        </Bar>
        {comparison.median !== null && (
          <ReferenceLine
            x={Number(comparison.median)}
            stroke="var(--muted-foreground)"
            strokeWidth={1.5}
            strokeDasharray="6 4"
            label={{
              value: `median ${comparison.shown_median}`,
              position: "top",
              className: "fill-muted-foreground",
            }}
          />
        )}
      </BarChart>
    </ChartContainer>
  );
}
