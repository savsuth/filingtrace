import { defineConfig, devices } from "@playwright/test";

// Starts the real FastAPI backend on a throwaway synthetic database and the production
// Next.js server, then drives the pages in Chromium. Needs WI_TEST_ADMIN_DATABASE_URL, as
// the backend's database tests do.
const API_PORT = 8765;
const WEB_PORT = 3765;
// A person's own copy, which starts empty and which its owner can change (own.spec.ts).
const OWN_API_PORT = 8766;
const OWN_MANAGE_PORT = 8767;
export const OWN_WEB_PORT = 3766;

export default defineConfig({
  testDir: "tests/e2e",
  forbidOnly: !!process.env.CI,
  retries: 0,
  reporter: process.env.CI ? "github" : "list",
  use: { baseURL: `http://127.0.0.1:${WEB_PORT}`, trace: "retain-on-failure" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    {
      command: `uv run --directory ../backend python -m tests.serve_synthetic --port ${API_PORT}`,
      url: `http://127.0.0.1:${API_PORT}/api/v1/health`,
      // macOS can hide the editable install's .pth file, which Python then skips.
      env: { PYTHONPATH: "src" },
      gracefulShutdown: { signal: "SIGTERM", timeout: 10_000 }, // drops the database
      reuseExistingServer: false,
      timeout: 120_000,
    },
    {
      command: "npm run start:standalone",
      url: `http://127.0.0.1:${WEB_PORT}`,
      env: {
        API_INTERNAL_URL: `http://127.0.0.1:${API_PORT}`,
        PORT: String(WEB_PORT),
        HOSTNAME: "127.0.0.1",
      },
      reuseExistingServer: false,
      timeout: 120_000,
    },
    {
      command: `uv run --directory ../backend python -m tests.serve_own --port ${OWN_API_PORT} --manage-port ${OWN_MANAGE_PORT}`,
      url: `http://127.0.0.1:${OWN_API_PORT}/api/v1/health`,
      env: { PYTHONPATH: "src" },
      gracefulShutdown: { signal: "SIGTERM", timeout: 10_000 },
      reuseExistingServer: false,
      timeout: 120_000,
    },
    {
      // The first site's server has put the static files in place.
      command: "node .next/standalone/server.js",
      url: `http://127.0.0.1:${OWN_WEB_PORT}`,
      env: {
        API_INTERNAL_URL: `http://127.0.0.1:${OWN_API_PORT}`,
        MANAGE_INTERNAL_URL: `http://127.0.0.1:${OWN_MANAGE_PORT}`,
        PORT: String(OWN_WEB_PORT),
        HOSTNAME: "127.0.0.1",
      },
      reuseExistingServer: false,
      timeout: 120_000,
    },
  ],
});
