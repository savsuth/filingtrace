"use client";

// Generic metric chart (shadcn/ui chart on Recharts 3). Values arrive as exact decimal
// strings from the API and are converted to numbers here only for drawing.
import { CartesianGrid, Line, LineChart, XAxis, YAxis } from "recharts";

import {
  type ChartConfig,
  ChartContainer,
  ChartTooltip,
  ChartTooltipContent,
} from "@/components/ui/chart";

export type MetricPoint = { period: string; value: string };

export function MetricLineChart({ label, points }: { label: string; points: MetricPoint[] }) {
  if (points.length === 0) {
    return <p className="text-sm text-muted-foreground">No {label.toLowerCase()} data yet.</p>;
  }
  const config = { value: { label, color: "var(--chart-1)" } } satisfies ChartConfig;
  const data = points.map((p) => ({ period: p.period, value: Number(p.value) }));
  return (
    <ChartContainer config={config} className="h-64 w-full">
      <LineChart data={data} margin={{ left: 12, right: 12 }}>
        <CartesianGrid vertical={false} />
        <XAxis dataKey="period" tickLine={false} axisLine={false} />
        <YAxis tickLine={false} axisLine={false} width={64} />
        <ChartTooltip content={<ChartTooltipContent />} />
        <Line dataKey="value" stroke="var(--color-value)" strokeWidth={2} dot={false} />
      </LineChart>
    </ChartContainer>
  );
}
