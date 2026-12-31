// Typed access to the FastAPI backend. Types come only from the generated schema.
import { notFound } from "next/navigation";

import type { components, paths } from "./schema";

export type Schemas = components["schemas"];

type GetPath = {
  [P in keyof paths]: paths[P] extends { get: unknown } ? P : never;
}[keyof paths];

type GetResponse<P extends GetPath> = paths[P]["get"] extends {
  responses: { 200: { content: { "application/json": infer Body } } };
}
  ? Body
  : never;

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly path: string,
  ) {
    super(`API request ${path} failed with status ${status}`);
  }
}

/** Server-side base URL (Compose network); the browser uses same-origin `/api`. */
export function apiBaseUrl(): string {
  return process.env.API_INTERNAL_URL ?? "http://127.0.0.1:8000";
}

type Params<P extends GetPath, K extends "path" | "query"> = paths[P]["get"] extends {
  parameters: { [key in K]?: infer Values };
}
  ? NonNullable<Values>
  : never;

/** The URL of an endpoint, with its path parameters filled in and query appended. A list is
 * repeated under its name. */
function urlFor(path: string, params: Record<string, string>, query: Record<string, unknown>) {
  const filled = path.replace(/\{(\w+)\}/g, (_, name) => encodeURIComponent(params[name]));
  const search = new URLSearchParams();
  for (const [name, value] of Object.entries(query)) {
    for (const item of Array.isArray(value) ? value : [value]) {
      if (item !== undefined && item !== null) search.append(name, String(item));
    }
  }
  return `${apiBaseUrl()}${filled}${search.size > 0 ? `?${search}` : ""}`;
}

type Options<P extends GetPath> = { path?: Params<P, "path">; query?: Params<P, "query"> };

export async function apiGet<P extends GetPath>(
  path: P,
  options: Options<P> = {},
): Promise<GetResponse<P>> {
  const url = urlFor(path, { ...options.path }, { ...options.query });
  const response = await fetch(url, { cache: "no-store" });
  if (!response.ok) {
    throw new ApiError(response.status, path);
  }
  return (await response.json()) as GetResponse<P>;
}

/** As `apiGet`, but null for something that does not exist. */
export async function apiGetOrNull<P extends GetPath>(
  path: P,
  options: Options<P> = {},
): Promise<GetResponse<P> | null> {
  try {
    return await apiGet(path, options);
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return null;
    throw error;
  }
}

/** As `apiGet`, but shows the not-found page for something that does not exist (or cannot). */
export async function apiGetOr404<P extends GetPath>(
  path: P,
  options: Options<P> = {},
): Promise<GetResponse<P>> {
  try {
    return await apiGet(path, options);
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 422)) notFound();
    throw error;
  }
}
