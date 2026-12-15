import { MetricLineChart } from "@/components/charts/metric-line-chart";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { apiGet } from "@/lib/api/client";

export const dynamic = "force-dynamic";

async function apiStatus(): Promise<string> {
  try {
    const health = await apiGet("/api/v1/health");
    return `${health.status} (version ${health.version})`;
  } catch {
    return "unreachable";
  }
}

export default async function Home() {
  const status = await apiStatus();
  return (
    <main className="mx-auto flex max-w-3xl flex-col gap-6 p-8">
      <header>
        <h1 className="text-2xl font-semibold">weekly-intel</h1>
        <p className="text-muted-foreground">
          Evidence-backed weekly company and industry intelligence. Milestone M0: foundations.
        </p>
      </header>
      <Card>
        <CardHeader>
          <CardTitle>System status</CardTitle>
          <CardDescription>Read from the FastAPI backend through generated types.</CardDescription>
        </CardHeader>
        <CardContent>
          <p data-testid="api-status">API: {status}</p>
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle>Revenue</CardTitle>
          <CardDescription>Charts appear once M1 has loaded filings.</CardDescription>
        </CardHeader>
        <CardContent>
          <MetricLineChart label="Revenue" points={[]} />
        </CardContent>
      </Card>
    </main>
  );
}
