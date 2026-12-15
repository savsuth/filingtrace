// Typed access to the FastAPI backend. Types come only from the generated schema.
import type { paths } from "./schema";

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

export async function apiGet<P extends GetPath>(path: P): Promise<GetResponse<P>> {
  const response = await fetch(`${apiBaseUrl()}${path}`, { cache: "no-store" });
  if (!response.ok) {
    throw new ApiError(response.status, path);
  }
  return (await response.json()) as GetResponse<P>;
}
