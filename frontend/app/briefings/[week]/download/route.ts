// The stored Markdown, passed through, so the link also works without the reverse proxy.
import { apiBaseUrl } from "@/lib/api/client";

export async function GET(_: Request, { params }: RouteContext<"/briefings/[week]/download">) {
  const { week } = await params;
  const stored = await fetch(
    `${apiBaseUrl()}/api/v1/briefings/${encodeURIComponent(week)}.md`,
    { cache: "no-store" },
  );
  if (!stored.ok) return new Response("No such briefing\n", { status: 404 });
  return new Response(await stored.text(), {
    headers: {
      "Content-Type": "text/markdown; charset=utf-8",
      "Content-Disposition": stored.headers.get("Content-Disposition") ?? "attachment",
    },
  });
}
