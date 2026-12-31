import { expect, test } from "@playwright/test";

import { OWN_WEB_PORT } from "../../playwright.config";

// One copy, from setup to a comparison: each step needs the one before.
test.describe.configure({ mode: "serial" });
test.use({ baseURL: `http://localhost:${OWN_WEB_PORT}` });

test("an empty copy leads to setup, which needs agreement", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("link", { name: "Add a company" }).click();
  await expect(page).toHaveURL(/\/setup$/);
  await page.getByLabel("Name").fill("Pat Tester");
  await page.getByLabel("Email address").fill("pat@example.com");
  await page.getByRole("button", { name: "Complete setup" }).click();
  await expect(page).toHaveURL(/\/setup$/); // the browser asks for the agreement

  await page.getByRole("checkbox").check();
  await page.getByRole("button", { name: "Complete setup" }).click();
  await expect(page.getByRole("main").getByRole("alert")).toContainText("email address that SEC can reach");
  await page.getByLabel("Name").fill("Pat Tester");
  await page.getByLabel("Email address").fill("pat@tester-mail.org");
  await page.getByRole("checkbox").check();
  await page.getByRole("button", { name: "Complete setup" }).click();
  await expect(page).toHaveURL(/\/companies$/);
  await expect(page.getByText("No company has been added yet.")).toBeVisible();
});

test("companies are added by ticker, with their progress", async ({ page }) => {
  await page.goto("/companies");
  const ticker = page.getByLabel("Ticker or SEC number");
  const add = page.getByRole("button", { name: "Add company" });
  await ticker.fill("not a one");
  await add.click();
  await expect(page.getByRole("main").getByRole("alert")).toContainText("Enter a ticker symbol");
  for (const company of ["nope", "ownr", "own.b"]) {
    await ticker.fill(company);
    await add.click();
    await expect(page.getByTestId("activity").first()).toContainText(company.toUpperCase());
  }
  await expect(page.locator('[data-state="done"]')).toHaveCount(2, { timeout: 60_000 });
  await expect(page.locator('[data-state="failed"]')).toContainText("SEC lists no company with the ticker");
  await expect(page.getByRole("row", { name: /Owner Devices Inc/ })).toBeVisible();
  await page.getByRole("link", { name: "View OWNR" }).click();
  await expect(page.getByRole("heading", { name: /Owner Devices Inc/, level: 1 })).toBeVisible();
});

test("the added companies are compared like any others", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByTestId("data-status")).toContainText("2 companies covered");
  await expect(page.getByText("Not written")).toHaveCount(0);
  await page.goto("/peers");
  await expect(page.getByLabel("Group").locator("option").first()).toHaveText("All companies");
  await expect(page.getByTestId("comparison-table")).toBeVisible();
  await page.goto("/intelligence");
  await expect(page.getByTestId("consolidated-status")).toContainText("2 of 2 companies");
});

test("a company is removed after confirmation", async ({ page }) => {
  await page.goto("/companies");
  await page.getByRole("button", { name: "Remove Owner Bank Corp" }).click();
  await page.getByRole("button", { name: "Cancel" }).click();
  await page.getByRole("button", { name: "Remove Owner Bank Corp" }).click();
  await page.getByRole("button", { name: "Confirm removal of Owner Bank Corp" }).click();
  await expect(page.getByRole("row", { name: /Owner Bank Corp/ })).toHaveCount(0, { timeout: 30_000 });
  await expect(page.getByRole("row", { name: /Owner Devices Inc/ })).toBeVisible();
  expect((await page.goto("/companies/OWN.B"))?.status()).toBe(404);
});

test("by any other name than this computer's nothing can be changed", async ({ request }) => {
  const own = await (await request.get("/companies")).text();
  expect(own).toContain("Add company");
  const other = await (await request.get("/companies", { headers: { host: "filings.example.org" } })).text();
  expect(other).toContain("Changes are turned off");
  expect(other).toContain("Owner Devices Inc");
  expect(other).not.toContain("Add company");
  expect(other).not.toContain("Remove Owner Devices Inc");
});
