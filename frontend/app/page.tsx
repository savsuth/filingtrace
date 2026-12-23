import { ClaimList, PageHeader, Tag, TextLink, formatDate } from "@/components/page";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import { apiGet } from "@/lib/api/client";

async function LatestBriefing({ week }: { week: string }) {
  const briefing = await apiGet("/api/v1/briefings/{week}", { path: { week } });
  return (
    <Card>
      <CardHeader>
        <CardTitle>Week of {formatDate(week)}</CardTitle>
        <CardDescription>
          Executive summary. <TextLink href={`/briefings/${week}`}>Read the whole briefing</TextLink>
        </CardDescription>
      </CardHeader>
      <CardContent>
        <ClaimList claims={briefing.sections[0].claims} />
      </CardContent>
    </Card>
  );
}

export default async function Overview() {
  const [status, companies] = await Promise.all([
    apiGet("/api/v1/status"),
    apiGet("/api/v1/companies"),
  ]);
  return (
    <>
      <PageHeader title="Overview">
        <span data-testid="data-status">
          {status.companies_with_data} of {status.companies} companies have data, from{" "}
          {status.filings} filings.
        </span>
      </PageHeader>
      {status.latest_briefing_week ? (
        <LatestBriefing week={status.latest_briefing_week} />
      ) : (
        <p>No briefing has been published yet.</p>
      )}
      <Card>
        <CardHeader>
          <CardTitle>Companies</CardTitle>
        </CardHeader>
        <CardContent>
          {companies.length === 0 ? (
            <p>No companies are loaded.</p>
          ) : (
            <Table>
              <thead>
                <TableRow>
                  <TableHead>Ticker</TableHead>
                  <TableHead>Name</TableHead>
                  <TableHead>Latest quarter</TableHead>
                  <TableHead>Latest filing</TableHead>
                  <TableHead>Peer groups</TableHead>
                </TableRow>
              </thead>
              <tbody>
                {companies.map((company) => (
                  <TableRow key={company.ticker}>
                    <TableCell>
                      <TextLink href={`/companies/${company.ticker}`}>{company.ticker}</TextLink>
                    </TableCell>
                    <TableCell>{company.name}</TableCell>
                    <TableCell>{company.latest_quarter ?? "no data"}</TableCell>
                    <TableCell>
                      {company.latest_filing ? formatDate(company.latest_filing) : "none collected"}
                    </TableCell>
                    <TableCell className="flex flex-wrap gap-1">
                      {company.peer_groups.map((group) => (
                        <Tag key={group}>{group.replaceAll("_", " ")}</Tag>
                      ))}
                    </TableCell>
                  </TableRow>
                ))}
              </tbody>
            </Table>
          )}
        </CardContent>
      </Card>
    </>
  );
}
