import { defineConfig, devices } from "@playwright/test";

// Starts the real FastAPI backend (liveness needs no database) and the production
// Next.js server, then drives the page in Chromium.
const API_PORT = 8765;
const WEB_PORT = 3765;

export default defineConfig({
  testDir: "tests/e2e",
  forbidOnly: !!process.env.CI,
  retries: 0,
  reporter: process.env.CI ? "github" : "list",
  use: { baseURL: `http://127.0.0.1:${WEB_PORT}`, trace: "retain-on-failure" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    {
      command: `uv run --directory ../backend uvicorn weekly_intel.api.app:create_app --factory --port ${API_PORT}`,
      url: `http://127.0.0.1:${API_PORT}/api/v1/health`,
      env: {
        WI_DATABASE_URL: "postgresql+psycopg://e2e@127.0.0.1:9/unused",
      },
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
  ],
});
