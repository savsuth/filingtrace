"use client";

// One amount in dollars by quarter. The bars start at zero, so their lengths can be compared.
// As in the other charts, exact strings become numbers only to be drawn.
import { Bar, BarChart, CartesianGrid, Rectangle, XAxis, YAxis } from "recharts";

import { ChartNote, axisLabel } from "@/components/charts/metric-line-chart";
import { type ChartConfig, ChartContainer, ChartTooltip } from "@/components/ui/chart";
import type { Schemas } from "@/lib/api/client";
import { cn } from "@/lib/utils";

const config = { value: { color: "var(--chart-1)" } } satisfies ChartConfig;

type Point = Schemas["FigurePoint"];

/** The latest quarter in full color, those before it in a lighter step of the same hue. */
export function QuarterBarChart({
  name,
  points,
  className,
}: {
  name: string;
  points: Point[];
  className?: string;
}) {
  const data = points.map((point) => ({ ...point, value: Number(point.value) }));
  return (
    <ChartContainer config={config} className={cn("aspect-auto h-44 w-full", className)} aria-label={`${name} by quarter`}>
      <BarChart data={data} margin={{ top: 8, left: 0, right: 0 }}>
        <CartesianGrid vertical={false} />
        <XAxis dataKey="quarter" tickLine={false} axisLine={false} minTickGap={16} tickMargin={8} />
        <YAxis
          tickLine={false}
          axisLine={false}
          width={52}
          tickCount={4}
          tickFormatter={(value: number) => axisLabel(value, "USD")}
        />
        <ChartTooltip
          cursor={{ fill: "var(--muted)" }}
          content={({ active, payload }) => {
            const point = payload?.[0]?.payload as Point | undefined;
            if (!active || !point) return null;
            return <ChartNote title={point.quarter} shown={point.shown} />;
          }}
        />
        <Bar
          dataKey="value"
          maxBarSize={64}
          shape={({ index, ...bar }) => (
            <Rectangle
              {...bar}
              radius={[4, 4, 0, 0]}
              fill={index === data.length - 1 ? "var(--color-value)" : "var(--chart-1-soft)"}
            />
          )}
          isAnimationActive={false}
        />
      </BarChart>
    </ChartContainer>
  );
}
