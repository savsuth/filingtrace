import type { Metadata } from "next";
import { notFound, redirect } from "next/navigation";

import { SetupForm } from "@/components/manage";
import { PageHeader, Panel } from "@/components/page";
import { isOwnCopy, manageState } from "@/lib/api/manage";

export const metadata: Metadata = { title: "Setup" };

export default async function Setup() {
  if (!isOwnCopy()) notFound();
  const state = await manageState();
  // The companies page signs the owner in, and says what is wrong if the service is not there.
  if (!state?.details || state.details.ready) redirect("/companies");
  const { statement, daily_requests, contact_known } = state.details;
  return (
    <>
      <PageHeader title="Setup">
        Required once, before the first company is added.
      </PageHeader>
      <Panel title="Permission to download filings">
        <div className="flex max-w-[75ch] flex-col gap-3">
          <p>{statement}</p>
          <p>No more than {daily_requests.toLocaleString("en-US")} requests are sent in any 24 hours.</p>
        </div>
        <SetupForm contactKnown={contact_known} />
      </Panel>
    </>
  );
}
