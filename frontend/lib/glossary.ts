// What the names on the pages mean, in one plain sentence each.

/** Figures that companies report, by their key in the API. */
export const FIGURES: Record<string, [name: string, meaning: string]> = {
  revenue: ["Revenue", "What the company earned from its customers in the period, before any costs."],
  cost_of_revenue: ["Cost of revenue", "What it cost to make or deliver what was sold."],
  gross_profit: ["Gross profit", "Revenue minus the cost of revenue."],
  operating_expenses: ["Operating expenses", "The costs of running the business. Some companies include the cost of revenue."],
  operating_income: ["Operating income", "Profit from the business itself, before interest, investments and taxes."],
  net_income: ["Net income", "Profit after all costs, interest and taxes."],
  eps_diluted: ["Diluted earnings per share", "Net income divided by all shares, including those that could still be issued."],
  research_and_development: ["Research and development", "Spending on new products and technology."],
  operating_cash_flow: ["Operating cash flow", "Cash that the business brought in, after paying its running costs."],
  capital_expenditure: ["Capital expenditure", "Cash spent on long-lived assets such as buildings, servers and machines."],
  total_assets: ["Total assets", "Everything the company owns or is owed."],
  cash_and_equivalents: ["Cash and equivalents", "Cash, and investments that can be turned into cash almost at once."],
  debt_current: ["Current debt", "Borrowing that is due within a year."],
  long_term_debt: ["Long-term debt", "Borrowing that is due in more than a year. Some companies include the part due sooner."],
  current_assets: ["Current assets", "Assets expected to become cash within a year."],
  current_liabilities: ["Current liabilities", "What has to be paid within a year."],
  receivables: ["Accounts receivable", "Sales that customers have not paid for yet."],
  inventory: ["Inventory", "Goods and materials that have not been sold yet."],
  diluted_shares: ["Diluted shares", "The average number of shares, including those that could still be issued."],
  stockholders_equity: ["Stockholders' equity", "What is left for the owners: assets minus everything owed."],
  net_interest_income: ["Net interest income", "What a bank earns on loans and securities, minus what it pays on deposits and debt."],
  noninterest_expense: ["Noninterest expense", "A bank's running costs, such as pay, buildings and technology."],
  credit_loss_provision: ["Provision for credit losses", "What a bank sets aside for loans that may not be repaid."],
  deposits: ["Deposits", "Money that customers keep at a bank."],
};

/** Measures that are calculated from those figures, by their key in the API. */
export const MEASURES: Record<string, string> = {
  revenue_growth_yoy: "How much larger revenue was than in the same quarter a year earlier.",
  revenue_growth_qoq: "How much larger revenue was than in the quarter before. Seasons can move it.",
  revenue_growth_2y: "How much larger revenue was than in the same quarter two years earlier.",
  revenue_growth_3y: "How much larger revenue was than in the same quarter three years earlier.",
  operating_income_growth_yoy: "How much larger operating income was than in the same quarter a year earlier.",
  net_income_growth_yoy: "How much larger net income was than in the same quarter a year earlier.",
  net_interest_income_growth_yoy: "How much larger net interest income was than in the same quarter a year earlier.",
  gross_profit_calculated: "Revenue minus the cost of revenue, calculated here from the two filed amounts.",
  gross_margin: "The share of revenue left after the cost of what was sold.",
  operating_margin: "The share of revenue left as operating income.",
  net_margin: "The share of revenue left as net income.",
  operating_margin_change_yoy: "How far the operating margin moved from the same quarter a year earlier.",
  operating_cash_flow_margin: "Operating cash flow as a share of revenue.",
  free_cash_flow: "Operating cash flow minus capital expenditure. Negative means more cash went out than came in.",
  free_cash_flow_margin: "Free cash flow as a share of revenue.",
  free_cash_flow_margin_ttm: "Free cash flow as a share of revenue over the last four quarters, which evens out seasons.",
  cash_conversion_ttm: "Operating cash flow divided by net income over four quarters. Below 1x, profit is not fully arriving as cash.",
  total_debt: "Long-term debt plus current debt.",
  net_debt: "Total debt minus cash and equivalents. Negative means more cash than debt.",
  debt_to_equity: "Long-term debt compared with stockholders' equity.",
  current_ratio: "Current assets divided by current liabilities. Below 1x, more has to be paid within a year than is expected to come in.",
  receivables_growth_gap_yoy: "How much faster unpaid sales grew than revenue. A large gap can mean customers are paying later.",
  inventory_growth_gap_yoy: "How much faster inventory grew than revenue. A large gap can mean goods are selling more slowly, or stock is being built up.",
  diluted_share_change_yoy: "How the number of shares changed from a year earlier. A fall usually means that the company bought back its own shares.",
  equity_to_assets: "The share of assets that is paid for by the owners and not by borrowing.",
  capex_intensity: "How much of revenue is spent on long-lived assets.",
  capex_growth_yoy: "How much larger capital expenditure was than in the same quarter a year earlier.",
  capex_growth_gap_yoy: "How much faster capital expenditure grew than revenue.",
  rnd_intensity: "How much of revenue is spent on research and development.",
  efficiency_ratio: "A bank's running costs as a share of its revenue. Lower is more efficient.",
  credit_cost_ratio: "What a bank sets aside for bad loans, as a share of its revenue.",
  deposits_to_assets: "How much of a bank's assets is funded by deposits.",
};

/** Other words that the pages use. */
export const TERMS: [term: string, meaning: string][] = [
  ["10-Q and 10-K", "The reports that U.S. public companies file with the Securities and Exchange Commission (SEC): a 10-Q after each of the first three quarters, a 10-K after the full year."],
  ["Fiscal quarter", "A quarter of the company's own financial year, which can start in any month. Q3 FY2027 is the third quarter of the year the company calls fiscal 2027."],
  ["July to September 2026", "In a comparison, a calendar period stands for the fiscal quarter of each company that is closest to it. The exact quarter is shown beside the figures."],
  ["Year over year", "Compared with the same quarter a year earlier."],
  ["Quarter over quarter", "Compared with the quarter just before."],
  ["Percentage point (pp)", "The difference between two percentages. From 30% to 33% is a rise of 3 percentage points."],
  ["M, B, T and x", "In tables, M stands for million, B for billion and T for trillion U.S. dollars. 1.5x means one and a half times."],
  ["Segment", "A part of the business that the company reports on separately. Each company draws the lines its own way."],
  ["Restated", "A later filing gives a different amount for the same period. The latest amount is used, and the first one stays on record."],
  ["Median", "The middle value: half of the companies are above it and half below."],
  ["Limited comparability", "Marked with an asterisk. The company defines the figure differently, so it should not be ranked against the others."],
];

/** The headings the figures and the measures are listed under, on every page. */
export const FIGURE_GROUPS: [string, string[]][] = [
  [
    "Income statement",
    [
      "revenue",
      "cost_of_revenue",
      "gross_profit",
      "research_and_development",
      "operating_expenses",
      "operating_income",
      "net_income",
      "eps_diluted",
      "net_interest_income",
      "noninterest_expense",
      "credit_loss_provision",
    ],
  ],
  ["Cash flow", ["operating_cash_flow", "capital_expenditure"]],
  [
    "Balance sheet, quarter end",
    [
      "cash_and_equivalents",
      "receivables",
      "inventory",
      "current_assets",
      "total_assets",
      "deposits",
      "current_liabilities",
      "debt_current",
      "long_term_debt",
      "stockholders_equity",
    ],
  ],
];

export const MEASURE_GROUPS: [string, string][] = [
  ["growth", "Growth"],
  ["margin", "Margins"],
  ["cash_flow", "Cash flow"],
  ["investment", "Investment"],
  ["balance_sheet", "Balance sheet"],
];

/** What the site says instead of a value, or beside one. */
export const VALUE_STATES: [term: string, meaning: string][] = [
  ["\u2013 (dash)", "No value is on record. It never means zero."],
  ["n/a, not applicable", "The figure or measure does not fit this kind of company, such as gross margin at a bank."],
  ["Not reported", "The report was read and does not give this figure as tagged data."],
  ["Not available", "A measure cannot be calculated, because a figure it needs is missing."],
  ["Not meaningful", "The calculation would divide by zero or by a negative amount, such as growth from a loss."],
  ["Under review", "The filed amounts leave the figure in doubt. It is held back until that is settled."],
];

/** How far a figure was compared with the printed statements. */
export const CHECK_MEANINGS: [term: string, meaning: string][] = [
  ["Not checked", "The figure comes from the filing's tagged data and has not been compared with a printed statement."],
  ["Partially matched", "A program found some of the printed values it compared."],
  ["Programmatically matched", "A program found all of the printed values it compared."],
  ["Human reviewed", "A person compared the figure with the filing."],
  ["Unresolved", "A printed value differs from the figure, or none of them matched it."],
];

export const STATUS_MEANINGS: [term: string, meaning: string][] = [
  ["Not yet tested", "No quarter has been reported since it was written."],
  ["Strengthening", "The latest quarter supports it."],
  ["Supported", "At least four quarters in a row support it."],
  ["Weakening", "The latest quarter contradicts it."],
  ["Not supported", "At least two quarters in a row contradict it."],
  ["Reversed", "It was supported, and then at least two quarters in a row contradicted it."],
  ["Confirmed or rejected", "The number of quarters set in advance was reached, for it or against it."],
  ["Inconclusive", "Time ran out before either number was reached."],
  ["Low, medium or high confidence", "How much evidence stands behind the status. It counts quarters and is not a probability."],
];
