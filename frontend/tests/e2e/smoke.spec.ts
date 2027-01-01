import { expect, test } from "@playwright/test";

// The data is the synthetic dataset (backend/src/weekly_intel/synthetic).

test("overview shows persisted data and says it is synthetic", async ({ page }) => {
  await page.goto("/");

  await expect(page).toHaveTitle("FilingTrace");
  await expect(page.getByTestId("synthetic-banner")).toBeVisible();
  await expect(page.getByTestId("data-status")).toHaveText(
    "6 companies covered, from 40 filings.",
  );
  await expect(page.getByText(/^Two of the six companies covered filed a report this week: /)).toBeVisible();
  // Guards the Tailwind CSS pipeline: `page-grid` must compile to a real style.
  await expect(page.locator("main")).toHaveCSS("display", "grid");
});

test("the latest filer's chart keeps its height in a quiet week", async ({ page }) => {
  await page.goto("/");
  // A week without reports leaves the summary beside the chart almost empty.
  await page.getByTestId("claim").evaluateAll((claims) => claims.forEach((claim) => claim.remove()));

  const chart = await page.getByLabel("Revenue by quarter").boundingBox();
  expect(chart?.height).toBeGreaterThan(150);
});

test("a claim leads through its evidence to the filed facts", async ({ page }) => {
  await page.goto("/briefings");
  await page.getByRole("link", { name: "Week of Dec 14, 2026" }).click();
  const claim = page
    .getByTestId("claim")
    .filter({ hasText: "operating margin fell 3.2 percentage points to 24.0%" })
    .first();
  await claim.getByRole("link").first().click();

  await expect(page.getByTestId("value")).toHaveText("24.0%");
  await expect(page.getByText("operating income \u00f7 revenue", { exact: true })).toBeVisible();
  await expect(page.getByTestId("source-fact")).toHaveCount(2);
  await expect(page.getByText("us-gaap:OperatingIncomeLoss")).toBeVisible();
  await expect(page.getByText("there is no SEC page").first()).toBeVisible();

  // And onwards: to the peers in the same quarter, and back to the sentence.
  await page.getByRole("link", { name: "compare with synthetic chips" }).click();
  await expect(page).toHaveURL(/metric=operating_margin&quarter=2026Q3/);
  await expect(page.getByRole("heading", { name: /Operating margin, July to September 2026/ })).toBeVisible();
  await page.getByRole("link", { name: "24.0%" }).first().click();
  await page.getByRole("link", { name: /Week of Dec 14, 2026, section 3/ }).first().click();
  await expect(page).toHaveURL(/briefings\/2026-12-14#section-3/);
});

test("a figure no filing confirms says so, and no figure looks confirmed", async ({ page }) => {
  await page.goto("/peers?metric=operating_margin");
  await page.getByRole("link", { name: "24.0%" }).first().click();
  await expect(page.getByRole("note").filter({ hasText: "Before relying" })).toContainText(
    "Not matched to a printed filing",
  );

  await page.goto("/companies/ZALDR");
  await expect(page.getByTestId("validation")).toContainText("Programmatically matched");
  await expect(page.getByTestId("validation")).not.toContainText("Human reviewed");
  await page.goto("/coverage");
  const checks = page.getByTestId("checks").getByRole("row");
  await expect(checks).toHaveCount(7);
  await expect(checks.first()).toContainText("Human reviewed");
  for (const row of (await checks.all()).slice(1)) {
    await expect(row.getByRole("cell").nth(1)).toHaveText("0");
  }
});

test("a restated amount shows what was first reported", async ({ page }) => {
  await page.goto("/briefings/2026-08-10");
  const claim = page.getByTestId("claim").filter({ hasText: "restated" }).first();
  await claim.getByRole("link", { name: /Evidence X/ }).first().click();

  await expect(page.getByTestId("restated")).toContainText("First reported as");
  await expect(page.getByTestId("restated")).toContainText("10-Q");
});

test("segment growth comes from one report and leads to its facts", async ({ page }) => {
  await page.goto("/companies/ZALDR");
  const segments = page.getByTestId("segments");
  await expect(segments.getByRole("row", { name: /Compute/ }).first()).toContainText("%");
  await segments.getByRole("link", { name: /Evidence X/ }).first().click();

  await expect(page.getByText("Segment: ")).toBeVisible();
  await expect(page.getByTestId("source-fact")).toHaveCount(1);
});

test("simulated interpretations are labelled as such", async ({ page }) => {
  await page.goto("/briefings/2026-11-02");

  await expect(page.getByText("Simulated model output.")).toBeVisible();
  await expect(page.getByText("Written by AI", { exact: true })).toHaveCount(1);
});

test("a briefing says what it rests on and what could change it", async ({ page }) => {
  await page.goto("/briefings/2026-12-14");
  await expect(page.getByRole("note").filter({ hasText: "Incomplete evidence." })).toContainText(
    "1 stored report could not be used (Elm Systems (synthetic))",
  );
  await expect(page.getByRole("heading", { name: "What this briefing is based on" })).toBeVisible();
  await expect(page.getByText("matched to invented statements").first()).toBeVisible();
});

test("the briefing downloads as the stored Markdown", async ({ request }) => {
  const response = await request.get("/briefings/2026-12-14/download");

  expect(response.headers()["content-disposition"]).toContain("briefing-2026-12-14.md");
  expect(await response.text()).toContain("SYNTHETIC DATA");
});

test("a company page charts its metrics and names what is missing", async ({ page }) => {
  await page.goto("/companies/ZELMS");

  const growth = page.locator("#revenue_growth_yoy");
  await expect(growth.locator("svg path.recharts-line-curve")).toBeVisible();
  await growth.getByText("Values and evidence").click();
  await expect(growth.getByRole("table").getByRole("link", { name: "12.1%" })).toBeVisible();
  await expect(growth.getByTestId("missing").getByRole("link", { name: /^Q\d FY\d{4}$/ }).first()).toBeVisible();
});

test("a quarter without a value is bridged by a dashed line and named", async ({ page }) => {
  await page.goto("/companies/ZELMS");
  const growth = page.locator("#revenue_growth_yoy");
  await expect(growth.locator("line.recharts-reference-line-line")).toHaveCount(1);
  await expect(growth.getByText("Dashed line: no value for the quarters between.")).toBeVisible();

  // Six values, the last two with an empty quarter between them.
  const dots = growth.locator("svg circle[data-value]");
  await expect(dots).toHaveCount(6);
  await growth.locator("svg").first().scrollIntoViewIfNeeded();
  const [before, after] = [await dots.nth(4).boundingBox(), await dots.nth(5).boundingBox()];
  await page.mouse.move((before!.x + after!.x + after!.width) / 2, after!.y + 10);
  await expect(growth.locator(".recharts-tooltip-wrapper")).toContainText("Not available");
});

test("a measure with too few values says why instead of drawing a chart", async ({ page }) => {
  await page.goto("/companies/ZDOGW");
  const none = page.locator("#revenue_growth_3y");
  await expect(none.getByTestId("no-chart")).toContainText("revenue three years earlier (no filing on record)");
  const one = page.locator("#revenue_growth_2y");
  await expect(one.getByTestId("no-chart")).toHaveText(/^Only Q\d FY\d{4} has a value\. /);
  await expect(one.locator("[data-slot=chart]")).toHaveCount(0);
});

test("the axis of a multiple is not in dollars", async ({ page }) => {
  await page.goto("/companies/ZALDR");
  const labels = page.locator("#current_ratio .recharts-yAxis-tick-labels text");
  await expect(labels.first()).toHaveText(/^[\d.]+x$/);
});

test("the quarterly history leads from a dollar figure to its filings", async ({ page }) => {
  await page.goto("/companies/ZALDR");
  await expect(page.getByTestId("snapshot").getByRole("link", { name: "$9.9B" })).toBeVisible();
  await expect(page.getByTestId("performance").locator(".recharts-bar-rectangle").first()).toBeVisible();

  const flow = page.getByTestId("history").getByRole("row", { name: /^Operating cash flow/ });
  await flow.getByRole("link").first().click(); // the newest quarter comes first
  await expect(page).toHaveURL(/evidence\/C\d+/); // a quarter that no filing states alone
  await expect(page.getByTestId("source-fact")).toHaveCount(2);
});

test("peers are compared on the chosen metric", async ({ page }) => {
  await page.goto("/peers");
  await page.getByLabel("Group").selectOption({ label: "Synthetic chips" });
  await page.getByLabel("Measure").selectOption({ label: "Gross margin" });
  await page.getByRole("button", { name: "Compare" }).click();

  await expect(page).toHaveURL(/metric=gross_margin/);
  await expect(page.getByRole("heading", { name: /Gross margin, July to September 2026/ })).toBeVisible();
  await expect(page.getByText("median 50.0%")).toBeVisible();
  await expect(page.locator(".recharts-bar-rectangle")).toHaveCount(3);
});

test("pointing at a company in the comparison names it and its value", async ({ page }) => {
  await page.goto("/peers?metric=gross_margin");
  const chart = page.getByLabel("Gross margin by company");
  await chart.locator(".recharts-bar-rectangle").first().hover();
  await expect(chart.locator(".recharts-tooltip-wrapper")).toContainText(/\(synthetic\)\s*\d+\.\d%/);
});

test("the reader chooses the companies to compare", async ({ page }) => {
  await page.goto("/peers?metric=gross_margin");
  const compare = page.getByRole("button", { name: "Compare" });
  const companies = page.getByRole("group", { name: "Companies" });
  await expect(companies.getByRole("checkbox", { checked: true })).toHaveCount(6);

  await page.getByLabel("Group").selectOption({ label: "Synthetic chips" });
  await expect(companies.getByRole("checkbox", { checked: true })).toHaveCount(3);
  const ticked = companies.getByRole("checkbox", { checked: true });
  for (let left = 3; left > 0; left--) {
    await ticked.first().click();
    await expect(ticked).toHaveCount(left - 1);
  }
  await expect(compare).toBeDisabled();
  await companies.getByLabel(/Alder/).check();
  await companies.getByLabel(/Elm Systems/).check();
  await compare.click();

  await expect(page).toHaveURL(/company=ZALDR&company=Z/);
  await expect(page.getByLabel("Group")).toHaveValue("");
  await expect(page.locator(".recharts-bar-rectangle")).toHaveCount(2);
  await expect(page.getByTestId("comparison-table").locator("thead th")).toHaveCount(3);
  await page.reload();
  await expect(companies.getByRole("checkbox", { checked: true })).toHaveCount(2);
});

test("a site that only shows data offers no changes", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Companies" })).toHaveCount(0);
  for (const path of ["/companies", "/setup"]) {
    expect((await page.goto(path))?.status()).toBe(404);
  }
});

test("the six companies are read side by side, with what cannot be compared", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByTestId("development").first()).toBeVisible();
  await page.getByRole("link", { name: "View all findings" }).click();

  await expect(page.getByTestId("consolidated-status")).toContainText("6 of 6 companies have data");
  await expect(page.getByText("Mixed results").first()).toBeVisible();
  await expect(page.getByText("Not measured").first()).toBeVisible();
  await page.getByRole("link", { name: "View all figures" }).click();
  await expect(page).toHaveURL(/peers#measures/);
  const table = page.getByTestId("comparison-table");
  const grossMargin = table.getByRole("row", { name: /^Gross margin / });
  await expect(grossMargin.getByRole("cell", { name: "n/a" })).toHaveCount(1); // the bank
  await expect(page.locator("#limits li").first()).toBeVisible();
  await grossMargin.getByRole("link").first().click();
  await expect(page).toHaveURL(/\/evidence\/M\d+/);
});

test("a bank's margin is shown with its limit and never ranked", async ({ page }) => {
  await page.goto("/peers?metric=net_margin");

  await expect(page.getByText(/Fir Bank \(synthetic\): .* Left out of the chart and the median\./)).toBeVisible();
  await expect(page.locator(".recharts-yAxis")).not.toContainText("ZFIRB");
  await expect(page.getByTestId("peer-history").getByRole("row")).toHaveCount(7);
});

test("a hypothesis shows both sides and what would settle it", async ({ page }) => {
  await page.goto("/hypotheses");
  const open = page.getByTestId("hypothesis").filter({ hasText: "ZALDR" }).first();

  await expect(open).toContainText("Supporting evidence");
  await expect(open).toContainText("Contradicting evidence");
  await expect(open).toContainText("would reject it");
  await expect(open).toContainText("is an estimate and has not been announced.");
});

test("hypotheses and coverage come from the database", async ({ page }) => {
  await page.goto("/hypotheses");
  await expect(page.getByTestId("hypothesis")).toHaveCount(6);
  const confirmed = page.getByTestId("hypothesis").filter({ hasText: "ZDOGW" });
  await expect(confirmed.getByTestId("status")).toHaveText("Confirmed");
  await confirmed.getByText(/History, newest first/).click();
  await expect(confirmed.getByTestId("hypothesis-event").first()).toContainText("Confirmed");
  await expect(confirmed.getByRole("link", { name: /Evidence F/ }).first()).toBeVisible();

  await page.goto("/coverage");
  await expect(page.getByRole("row", { name: /Elm Systems/ }).first()).toContainText("11");
});

test("the guide explains every measure that the site shows", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("link", { name: "guide", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Guide", level: 1 })).toBeVisible();

  const explained = await page.locator("#measures dt").allTextContents();
  await page.goto("/peers");
  const offered = await page.getByLabel("Measure").locator("option").allTextContents();
  expect(explained.toSorted()).toEqual(offered.map((name) => name.trim()).toSorted());

  await page.goto("/coverage");
  const checks = page.getByRole("columnheader", { name: /matched|checked|reviewed|Unresolved/i });
  const labels = await checks.allTextContents();
  expect(labels.length).toBeGreaterThan(0);
  await page.goto("/guide");
  for (const label of labels) {
    await expect(page.locator("#labels dt").getByText(label.trim(), { exact: true })).toBeVisible();
  }
});

test("an unknown address is a 404 page", async ({ page }) => {
  for (const path of ["/companies/NOPE", "/companies/ZALDR/report", "/evidence/zz", "/briefings/2020-01-06"]) {
    const response = await page.goto(path);
    expect(response?.status()).toBe(404);
    await expect(page.getByText("The requested page does not exist.")).toBeVisible();
  }
});
