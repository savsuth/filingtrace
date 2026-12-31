"use server";

import { refresh } from "next/cache";
import { cookies, headers } from "next/headers";
import { redirect } from "next/navigation";

import { type Manage, OWNER_COOKIE, manage } from "@/lib/api/manage";

/** Why it was not done, or null. The service checks who is asking, every time. */
export type Outcome = { problem: string | null };

async function send(path: string, method: string, body?: unknown, unusable = "The request was not accepted.") {
  const response = await manage(path, method, body).catch(() => null);
  if (response === null) return { problem: "The update service is not running." };
  if (response.ok) return { problem: null, response };
  if (response.status === 422) return { problem: unusable };
  const { title } = (await response.json()) as Manage["Problem"];
  return { problem: `${title.charAt(0).toUpperCase()}${title.slice(1)}.` };
}

export async function signIn(_: Outcome, form: FormData): Promise<Outcome> {
  const { problem, response } = await send("/sign-in", "POST", { password: form.get("password") });
  if (!response) return { problem };
  const { token } = (await response.json()) as Manage["Token"];
  (await cookies()).set(OWNER_COOKIE, token, {
    httpOnly: true,
    sameSite: "lax",
    secure: (await headers()).get("x-forwarded-proto") === "https",
    maxAge: 30 * 24 * 60 * 60,
  });
  refresh();
  return { problem: null };
}

export async function setUp(_: Outcome, form: FormData): Promise<Outcome> {
  const { problem } = await send(
    "/setup",
    "POST",
    { name: form.get("name") ?? "", email: form.get("email") ?? "", agreed: form.get("agreed") === "yes" },
    "Agreement is required before anything is downloaded.",
  );
  if (problem) return { problem };
  redirect("/companies");
}

export async function addCompany(_: Outcome, form: FormData): Promise<Outcome> {
  const company = String(form.get("company") ?? "").trim();
  const { problem } = await send(
    "/companies",
    "POST",
    { company, years: Number(form.get("years")) },
    "Enter a ticker symbol, such as AMD, or an SEC number (CIK).",
  );
  if (!problem) refresh();
  return { problem };
}

export async function removeCompany(_: Outcome, form: FormData): Promise<Outcome> {
  const { problem } = await send(`/companies/${encodeURIComponent(String(form.get("ticker")))}`, "DELETE");
  if (!problem) refresh();
  return { problem };
}
