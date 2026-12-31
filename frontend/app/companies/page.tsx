import { Check, CircleAlert, Clock, LoaderCircle } from "lucide-react";
import type { Metadata } from "next";
import { notFound, redirect } from "next/navigation";

import { AddCompanyForm, KeepCurrent, RemoveCompany, SignInForm } from "@/components/manage";
import { PageHeader, Panel, TextLink, datesInWords, formatDate } from "@/components/page";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import { type Schemas, apiGet } from "@/lib/api/client";
import { type Manage, isOwnCopy, manageState } from "@/lib/api/manage";

export const metadata: Metadata = { title: "Companies" };

const STATES = {
  waiting: [Clock, "Waiting"],
  running: [LoaderCircle, "In progress"],
  done: [Check, "Completed"],
  failed: [CircleAlert, "Not completed"],
} as const;

function sentence(text: string) {
  const words = datesInWords(text);
  return `${words.charAt(0).toUpperCase()}${words.slice(1)}${words.endsWith(".") ? "" : "."}`;
}

function ActivityItem({ item }: { item: Manage["Activity"] }) {
  const [Icon, label] = STATES[item.state];
  const name = item.ticker ?? item.company;
  return (
    <li className="flex gap-3 py-4 first:pt-0 last:pb-0" data-testid="activity" data-state={item.state}>
      <Icon
        aria-hidden
        className={`mt-1 size-4 shrink-0 ${item.state === "running" ? "text-chart-1 motion-safe:animate-spin" : item.state === "failed" ? "text-destructive" : "text-muted-foreground"}`}
      />
      <div className="flex min-w-0 flex-col gap-1">
        <p className="font-medium">
          {item.kind === "add" ? "Addition" : "Removal"} of {name}
          <span className="font-normal text-muted-foreground">: {label.toLowerCase()}</span>
        </p>
        {item.problem && <p className="max-w-[75ch] text-sm text-destructive">{sentence(item.problem)}</p>}
        {item.steps.length > 0 && (
          <ul className="flex max-w-[75ch] flex-col gap-0.5 text-sm text-muted-foreground">
            {item.steps.map((step, index) => (
              <li key={index} className={item.state === "running" && index === item.steps.length - 1 ? "text-foreground" : undefined}>
                {sentence(step)}
              </li>
            ))}
          </ul>
        )}
        {item.kind === "add" && item.state === "done" && item.ticker && (
          <p className="text-sm">
            <TextLink href={`/companies/${item.ticker}`}>View {item.ticker}</TextLink>
          </p>
        )}
      </div>
    </li>
  );
}

function CompanyList({ companies, owner }: { companies: Schemas["Company"][]; owner: boolean }) {
  if (companies.length === 0) return <p>No company has been added yet.</p>;
  return (
    <Table>
      <thead>
        <TableRow className="hover:bg-transparent">
          <TableHead className="pl-0">Company</TableHead>
          <TableHead>Ticker</TableHead>
          <TableHead>Latest quarter</TableHead>
          <TableHead>Latest filing</TableHead>
          <TableHead className="text-right">Filings</TableHead>
          {owner && (
            <TableHead>
              <span className="sr-only">Removal</span>
            </TableHead>
          )}
        </TableRow>
      </thead>
      <tbody>
        {companies.map((company) => (
          <TableRow key={company.ticker}>
            <TableCell className="pl-0 font-medium">
              <TextLink href={`/companies/${company.ticker}`}>{company.name}</TextLink>
            </TableCell>
            <TableCell>{company.ticker}</TableCell>
            <TableCell>{company.latest_quarter ?? "No figures"}</TableCell>
            <TableCell>{company.latest_filing && formatDate(company.latest_filing)}</TableCell>
            <TableCell className="text-right">{company.filings}</TableCell>
            {owner && (
              <TableCell className="text-right">
                <RemoveCompany ticker={company.ticker} name={company.name} />
              </TableCell>
            )}
          </TableRow>
        ))}
      </tbody>
    </Table>
  );
}

function inWords(time: string) {
  const clock = new Date(time).toISOString().slice(11, 16);
  return `${formatDate(time)} at ${clock} UTC`;
}

function DailyCheck({ check, empty }: { check: Manage["Check"]; empty: boolean }) {
  if (check.running) return <p>A check for new filings is in progress.</p>;
  if (empty) return <p>Checks begin after the first company has been added.</p>;
  if (!check.tried || !check.next) return <p>The first check is about to begin.</p>;
  const complete = check.finished !== null && check.finished >= check.tried;
  return (
    <div className="flex flex-col gap-1">
      <p>
        {complete
          ? `The last check was completed on ${inWords(check.tried)}.`
          : `The check on ${inWords(check.tried)} was not completed.`}{" "}
        The next check follows after {inWords(check.next)}.
      </p>
      {check.result?.split("\n").map((line) => (
        <p key={line} className="text-sm text-muted-foreground">
          {sentence(line)}
        </p>
      ))}
    </div>
  );
}

export default async function Companies() {
  if (!isOwnCopy()) notFound();
  const [state, companies] = await Promise.all([manageState(), apiGet("/api/v1/companies")]);
  const details = state?.details;
  if (details && !details.ready) redirect("/setup");
  const busy = details?.activity.some((item) => ["waiting", "running"].includes(item.state)) || details?.check.running;
  return (
    <>
      <PageHeader title="Companies">
        The companies covered by this copy. Any company that files Forms 10-K and 10-Q with SEC can be added.
      </PageHeader>
      {details && <KeepCurrent every={busy ? 2_000 : 60_000} />}
      {!state && (
        <Panel title="Changes are currently unavailable">
          <p>The update service is not running. Companies cannot be added or removed, and new filings are not checked.</p>
        </Panel>
      )}
      {state?.access === "password" && (
        <Panel title="Owner sign-in" note="Only the owner of this copy can add or remove companies.">
          <SignInForm />
        </Panel>
      )}
      {state?.access === "off" && (
        <Panel title="Changes are turned off">
          <p className="max-w-[75ch]">
            This copy can be reached by others, and no owner password has been set. To add or remove companies, set
            WI_OWNER_PASSWORD and restart, or open the site on the computer that runs it.
          </p>
        </Panel>
      )}
      {details && (
        <Panel
          title="Add a company"
          note="Past filings are downloaded and all measures are calculated. This usually takes one to three minutes."
        >
          <AddCompanyForm />
          {details.activity.length > 0 && (
            <ul className="divide-y border-t pt-5" aria-label="Recent activity" aria-live="polite">
              {details.activity.toReversed().map((item) => (
                <ActivityItem key={item.id} item={item} />
              ))}
            </ul>
          )}
        </Panel>
      )}
      <Panel
        title="Companies on record"
        note={details && companies.length > 0 ? "Filings of a removed company are kept. Adding it again does not download them a second time." : undefined}
      >
        <CompanyList companies={companies} owner={Boolean(details)} />
      </Panel>
      {details && (
        <Panel title="Daily check for new filings">
          <DailyCheck check={details.check} empty={companies.length === 0} />
        </Panel>
      )}
    </>
  );
}
