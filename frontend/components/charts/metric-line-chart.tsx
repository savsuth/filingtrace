"use client";

// Generic metric chart (shadcn/ui chart on Recharts 3). Values arrive as exact decimal
// strings from the API and are converted to numbers here only for drawing; the tooltip
// shows the text the API formatted.
import { CartesianGrid, Line, LineChart, ReferenceLine, XAxis, YAxis } from "recharts";

import { type ChartConfig, ChartContainer, ChartTooltip } from "@/components/ui/chart";
import type { Schemas } from "@/lib/api/client";

/** Axis labels only: short, and never the place to read a value. */
export function axisLabel(value: number, unit: Schemas["MetricDefinition"]["unit"]) {
  if (unit === "ratio") return `${Math.round(value * 1000) / 10}%`;
  if (unit === "points") return `${Math.round(value * 1000) / 10}\u00a0pp`; // a plain space would wrap
  if (unit === "multiple") return `${Math.round(value * 100) / 100}x`;
  return `${value < 0 ? "-" : ""}$${Math.round(Math.abs(value) / 1e7) / 100}B`;
}

/** What the pointer is on: the quarter or company, and the value as the API wrote it. */
export function ChartNote({ title, shown }: { title: string; shown: string | null }) {
  return (
    <div className="rounded-md bg-ink px-2.5 py-1.5 text-xs text-ink-foreground shadow-md">
      <p className="text-ink-muted">{title}</p>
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
  // From the first value on. A later quarter without one stays on the axis and breaks the line.
  const data = points
    .slice(points.findIndex((p) => p.value !== null))
    .map((p) => ({ ...p, value: p.value === null ? null : Number(p.value) }));
  const valued = data.flatMap((p, index) => (p.value === null ? [] : [{ x: p.quarter, y: p.value, index }]));
  const gaps = valued.slice(1).flatMap((to, i) => (to.index - valued[i].index > 1 ? [[valued[i], to] as const] : []));
  const chart = (
    <ChartContainer config={config} className="h-40 w-full" aria-label={`${metric.name} by quarter`}>
      <LineChart data={data} margin={{ top: 8, left: 0, right: 12 }}>
        <CartesianGrid vertical={false} />
        <XAxis dataKey="quarter" tickLine={false} axisLine={false} minTickGap={24} tickMargin={8} />
        <YAxis
          tickLine={false}
          axisLine={false}
          width={58}
          tickCount={4}
          domain={["auto", "auto"]}
          tickFormatter={(value: number) => axisLabel(value, metric.unit)}
        />
        {gaps.map(([from, to]) => (
          <ReferenceLine
            key={from.x}
            segment={[from, to]}
            stroke="var(--chart-1-soft)"
            strokeWidth={1.5}
            strokeDasharray="3 4"
          />
        ))}
        <ChartTooltip
          filterNull={false}
          content={({ active, payload }) => {
            const point = payload?.[0]?.payload as Schemas["MetricPoint"] | undefined;
            if (!active || !point) return null;
            return <ChartNote title={point.quarter} shown={point.shown} />;
          }}
        />
        <Line
          dataKey="value"
          type="linear"
          stroke="var(--color-value)"
          strokeWidth={2}
          dot={({ key, cx, cy, index }) =>
            data[index].value !== null ? (
              <circle
                key={key}
                data-value
                cx={cx}
                cy={cy}
                r={index === data.length - 1 ? 4 : 3}
                fill="var(--color-value)"
                stroke="var(--card)"
                strokeWidth={index === data.length - 1 ? 2 : 1}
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
  if (gaps.length === 0) return chart;
  return (
    <div className="flex flex-col gap-1">
      {chart}
      <p className="text-xs text-muted-foreground">Dashed line: no value for the quarters between.</p>
    </div>
  );
}
