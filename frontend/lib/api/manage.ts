// A person's own copy can be changed from the site, through a service that only this server
// calls. Where MANAGE_INTERNAL_URL is not set, the site only shows what the database holds.
import { cookies, headers } from "next/headers";

import type { components } from "./manage-schema";

export type Manage = components["schemas"];

export const OWNER_COOKIE = "filingtrace-owner";

export function isOwnCopy() {
  return Boolean(process.env.MANAGE_INTERNAL_URL);
}

/** One call to the service, which decides from the visitor's address and token what is allowed. */
export async function manage(path: string, method = "GET", body?: unknown): Promise<Response> {
  const [cookieStore, headerStore] = await Promise.all([cookies(), headers()]);
  return fetch(`${process.env.MANAGE_INTERNAL_URL}/manage/v1${path}`, {
    method,
    cache: "no-store",
    headers: {
      "X-Site-Host": headerStore.get("host") ?? "",
      "X-Owner-Token": cookieStore.get(OWNER_COOKIE)?.value ?? "",
      ...(body === undefined ? {} : { "Content-Type": "application/json" }),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

/** What the visitor may see of the copy. Null when the service does not answer. */
export async function manageState(): Promise<Manage["State"] | null> {
  const response = await manage("/state").catch(() => null);
  return response?.ok ? ((await response.json()) as Manage["State"]) : null;
}
