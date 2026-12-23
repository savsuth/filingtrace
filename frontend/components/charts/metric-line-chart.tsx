"use client";

// Generic metric chart (shadcn/ui chart on Recharts 3). Values arrive as exact decimal
// strings from the API and are converted to numbers here only for drawing; the tooltip
// shows the text the API formatted.
import { CartesianGrid, Line, LineChart, XAxis, YAxis } from "recharts";

import { type ChartConfig, ChartContainer, ChartTooltip } from "@/components/ui/chart";
import type { Schemas } from "@/lib/api/client";

/** Axis labels only: short, and never the place to read a value. */
export function axisLabel(value: number, unit: Schemas["MetricDefinition"]["unit"]) {
  return unit === "ratio"
    ? `${Math.round(value * 1000) / 10}%`
    : `$${Math.round(value / 1e7) / 100}B`;
}

export function MetricLineChart({
  metric,
  points,
}: {
  metric: Schemas["MetricDefinition"];
  points: Schemas["MetricPoint"][];
}) {
  const config = {
    value: { label: metric.name, color: "var(--chart-1)" },
  } satisfies ChartConfig;
  // A quarter without a value stays on the axis and breaks the line.
  const data = points.map((p) => ({ ...p, value: p.value === null ? null : Number(p.value) }));
  return (
    <ChartContainer config={config} className="h-40 w-full" aria-label={`${metric.name} by quarter`}>
      <LineChart data={data} margin={{ top: 8, left: 0, right: 12 }}>
        <CartesianGrid vertical={false} />
        <XAxis dataKey="quarter" tickLine={false} axisLine={false} minTickGap={24} />
        <YAxis
          tickLine={false}
          axisLine={false}
          width={52}
          tickCount={4}
          domain={["auto", "auto"]}
          tickFormatter={(value: number) => axisLabel(value, metric.unit)}
        />
        <ChartTooltip
          content={({ active, payload }) => {
            const point = payload?.[0]?.payload as Schemas["MetricPoint"] | undefined;
            if (!active || !point) return null;
            return (
              <div className="rounded-md border bg-background px-2 py-1 text-xs shadow-sm">
                <p className="text-muted-foreground">{point.quarter}</p>
                <p className="font-medium tabular-nums">{point.shown}</p>
              </div>
            );
          }}
        />
        <Line
          dataKey="value"
          type="linear"
          stroke="var(--color-value)"
          strokeWidth={2}
          dot={{ r: 2 }}
          activeDot={{ r: 4 }}
          isAnimationActive={false}
        />
      </LineChart>
    </ChartContainer>
  );
}
