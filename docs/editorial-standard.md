# Editorial standard for company reports

For whoever writes `config/notes/TICKER.yaml`, a person or a model. It applies to any company. The reader
is informed but has not read the filings. The report should be clear on first reading, and every statement
should be traceable to a page or a stored figure.

## What each statement may claim

| Label | Holds | Wording |
|---|---|---|
| fact | What a filing states, and nothing more | "The company states / attributes / expects" |
| calculated | Written by code only | |
| interpretation | A conclusion from cited evidence, with a confidence | "consistent with", "may", "is likely to" |
| hypothesis | A proposition about later filings, with a confidence | "may ...", then "... would disprove this" |

Do not put a conclusion inside a fact. Do not raise a confidence to make a sentence read better. Give the
company's own explanation in full: if it names two causes, name both. If a page does not settle a point,
say so, or leave the point out and raise it with the person who asked for the report.

## How to build an analytical statement

Use as many of these steps as the evidence supports: what happened; what shows it; why it matters; what
may follow; what to watch. A figure that a table already shows earns a sentence only if the sentence adds
one of the later steps.

Relate figures that explain each other: growth and margins, profit and cash, cash and working capital,
debt and commitments. Separate what may be temporary (a charge, a longer quarter, shipment timing) from
what may last, and say when the filings cannot tell.

## Sections

Each section that has notes opens with one note marked `lead: true`. It says what matters most in the
section and why it matters to this company. Do not reuse one lead for every company.

| Section | Question it answers |
|---|---|
| 1 Company overview | An executive summary: position, main change, main strength, main risks, reliability of the figures, next checkpoint, and what the company does |
| 2 Revenue and segments | Where growth came from, and how durable that source is |
| 3 Profitability | Whether operations or one-time and financial items moved profit |
| 4 Cash flow | Whether profit turns into cash, and what the cash paid for |
| 5 Balance sheet | How liquid the company is, what its assets depend on, and what it owes or has promised |
| 6 Management and guidance | What management expects, what it assumes, and what it leaves unexplained |
| 7 Developments | Dated events in order, with their terms and conditions |
| 8 Risks | The exposures, and whether they share a cause |
| 9 Restatements | Whether a change affects profit or only classification |
| 10 What to monitor | Hypotheses first, then open questions, each with the figure or event to look at |

Adapt the questions to the business. For a bank, sections 3 to 5 are about net interest income, credit
losses, deposits and capital, not gross margin and inventory. For a subscription business, look at deferred
revenue; for a retailer, at inventory and leases. Explain a term of the industry the first time it appears.
State an observation once; repeat it in a later section only for a different implication.

## Language

- Plain, professional English. The precise word rather than the impressive one.
- Sentences of up to 35 words and one point per statement.
- No contractions, conversational phrases, promotion, drama or investment advice.
- Periods as `Q3 FY2027` and `FY2027`, as in the tables; days as `October 25, 2026`.
- "The previous quarter" and "a year earlier", never "recently".
- Amounts with their unit, `$65.5 billion`, also where the page prints 65,528 in millions. A change in a
  percentage is in percentage points.

## What the program checks

`wi company-report` refuses the notes, with a list of every problem, if one of these fails:

- The cited words are on the cited page, and each number and period is on a cited page or in a named figure.
- An interpretation or hypothesis states nothing as certain and gives no advice.
- A hypothesis says what would disprove it, and a fact has no words of judgment such as "likely".
- Contractions, listed conversational or promotional words, other date and period styles, sentences of
  more than 40 words, statements of more than 95, and a sentence said twice.
- Each section with notes has one lead.

It cannot tell whether a page was read rightly, whether a conclusion follows, or whether the text is good.
A person has to read the notes against the pages.
