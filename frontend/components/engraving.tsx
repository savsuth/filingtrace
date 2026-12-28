// The fine-line engraving of a share certificate. Its width follows `values`: on a company's
// page that is its revenue by quarter, so each company has its own. Decoration, not a chart.
import { cn } from "@/lib/utils";

const LINES = 26;
const STEPS = 150;
const WIDTH = 900;
const HEIGHT = 300;
const PLAIN = [0.25, 0.8, 0.45, 1, 0.55, 0.85, 0.4];

function envelope(values: number[], at: number) {
  const position = at * (values.length - 1);
  const left = Math.min(Math.floor(position), values.length - 2);
  const eased = (1 - Math.cos((position - left) * Math.PI)) / 2;
  return values[left] + (values[left + 1] - values[left]) * eased;
}

function line(values: number[], index: number) {
  const phase = (index / LINES) * Math.PI * 2;
  const points = Array.from({ length: STEPS + 1 }, (_, step) => {
    const at = step / STEPS;
    const wave =
      0.62 * Math.sin(at * Math.PI * 5 + phase) + 0.38 * Math.sin(at * Math.PI * 13 - phase * 2);
    const y = HEIGHT / 2 + wave * envelope(values, at) * HEIGHT * 0.48;
    return `${Math.round(at * WIDTH)},${y.toFixed(1)}`;
  });
  return `M${points.join("L")}`;
}

export function Engraving({ values = PLAIN, short }: { values?: number[]; short: boolean }) {
  const largest = Math.max(...values);
  if (values.length < 2 || largest <= 0) return null;
  const scaled = values.map((value) => 0.1 + 0.9 * Math.max(0, value / largest));
  return (
    <svg
      aria-hidden
      viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
      preserveAspectRatio="none"
      className={cn(
        "pointer-events-none absolute top-0 right-0 h-full w-full text-chart-1-soft opacity-20 [mask-image:linear-gradient(to_right,transparent_30%,black_85%)] md:opacity-50",
        short && "h-40",
      )}
    >
      {Array.from({ length: LINES }, (_, index) => (
        <path
          key={index}
          d={line(scaled, index)}
          fill="none"
          stroke="currentColor"
          strokeWidth={0.7}
          vectorEffect="non-scaling-stroke"
        />
      ))}
    </svg>
  );
}
