"use client";

// Generic metric chart (shadcn/ui chart on Recharts 3). Values arrive as exact decimal
// strings from the API and are converted to numbers here only for drawing; the tooltip
// shows the text the API formatted.
import { CartesianGrid, Line, LineChart, XAxis, YAxis } from "recharts";

import { type ChartConfig, ChartContainer, ChartTooltip } from "@/components/ui/chart";
import type { Schemas } from "@/lib/api/client";

/** Axis labels only: short, and never the place to read a value. */
export function axisLabel(value: number, unit: Schemas["MetricDefinition"]["unit"]) {
  if (unit === "ratio") return `${Math.round(value * 1000) / 10}%`;
  if (unit === "points") return `${Math.round(value * 1000) / 10} pp`;
  if (unit === "multiple") return `${Math.round(value * 100) / 100}x`;
  return `${value < 0 ? "-" : ""}$${Math.round(Math.abs(value) / 1e7) / 100}B`;
}

/** What the pointer is on: the quarter and the value as the API wrote it. */
export function ChartNote({ quarter, shown }: { quarter: string; shown: string | null }) {
  return (
    <div className="rounded-md bg-ink px-2.5 py-1.5 text-xs text-ink-foreground shadow-md">
      <p className="text-ink-muted">{quarter}</p>
      <p className="text-sm font-semibold tabular-nums">{shown}</p>
    </div>
  );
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
  // Marked: the latest value, and one that no line reaches.
  const marked = (index: number) =>
    data[index].value !== null &&
    (index === data.length - 1 ||
      ((data[index - 1]?.value ?? null) === null && (data[index + 1]?.value ?? null) === null));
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
            return <ChartNote quarter={point.quarter} shown={point.shown} />;
          }}
        />
        <Line
          dataKey="value"
          type="linear"
          stroke="var(--color-value)"
          strokeWidth={2}
          dot={({ key, cx, cy, index }) =>
            marked(index) ? (
              <circle
                key={key}
                cx={cx}
                cy={cy}
                r={4}
                fill="var(--color-value)"
                stroke="var(--card)"
                strokeWidth={2}
              />
            ) : (
              <g key={key} />
            )
          }
          activeDot={{ r: 5 }}
          isAnimationActive={false}
        />
      </LineChart>
    </ChartContainer>
  );
}
