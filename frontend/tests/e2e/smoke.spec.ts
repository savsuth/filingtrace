import { expect, test } from "@playwright/test";

test("home page shows API status read through generated types", async ({ page }) => {
  await page.goto("/");

  await expect(page.getByRole("heading", { name: "weekly-intel" })).toBeVisible();
  await expect(page.getByTestId("api-status")).toHaveText(/^API: ok \(version \d+\.\d+\.\d+\)$/);
  await expect(page.getByText("No revenue data yet.")).toBeVisible();
  // Guards the Tailwind CSS pipeline: `max-w-3xl` must compile to a real style.
  await expect(page.locator("main")).toHaveCSS("max-width", "768px");
});
