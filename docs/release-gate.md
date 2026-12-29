# Release gate

**Not production-ready. No figure is financially validated.** State of 2026-12-28, with 70
real filings of six companies loaded.

Each line is in exactly one section: the first that something still stands in the way of.
`backend/tests/unit/test_release_gate.py` checks that every test named here exists, and that the
open lines agree with the configuration: whoever approves a mapping or adds a transcription has to
change this page too. Whether the named tests pass is for the test run to say.

**Ready to be authorized** means: everything under "Offline-tested and passed" holds and C1 to C4 are
done. It says nothing about the numbers that come out. **A first validated company** needs D1 to D5 and R1 to R3 for
that company. **Production** needs every line but the last section, whose lines are decisions.

## Offline-tested and passed

Behaviour that does not depend on what real filings look like.

| Id | What | Evidence |
|---|---|---|
| P1 | No attempt after the 600th is sent, through retries, redirects, resumes and both stages | `unit/test_spike_a_budget.py::test_trouble_with_any_kind_of_document_never_passes_the_limit`, `unit/test_real_execution.py::test_both_stages_share_one_budget_of_600` |
| P2 | Only a proved minimum stops a run. An unread schema counts as unknown, never as without needs | `unit/test_spike_a_budget.py::test_the_true_cost_always_lies_between_the_two_numbers`, `unit/test_spike_a_budget.py::test_an_unread_schema_is_unknown_and_not_without_needs` |
| P3 | A withheld, unexpected, malformed or role-less document is requested or listed as a gap | `unit/test_spike_a_budget.py::test_a_withheld_document_is_never_passed_over`, `unit/test_spike_a_budget.py::test_missing_roles_ask_for_every_linkbase` |
| P4 | An interrupted run resumes to the same plan. A closed or unfinished one never passes for a whole one | `unit/test_spike_a_budget.py::test_an_interruption_changes_neither_the_plan_nor_the_cost`, `unit/test_real_execution.py::test_an_unfinished_campaign_never_passes_for_a_whole_one` |
| P5 | An authorization covers one exact plan. The example authorizes nothing | `unit/test_real_execution.py::test_an_authorization_that_does_not_fit_refuses_before_anything`, `unit/test_real_execution.py::test_the_example_authorizes_nothing_even_if_one_field_is_changed` |
| P6 | Rate limit, pauses, locks and the ledger survive crashes and restarts | `unit/test_sec_hardening.py`, `unit/test_torn_line_crashes.py`, `integration/test_sec_ledger_lock.py` |
| P7 | A review holds for exactly the files it names, nobody reviews their own work, and nothing is overwritten | `unit/test_validation_review.py`, `integration/test_two_person_workflow.py::test_nothing_that_was_written_is_ever_replaced` |
| P8 | The documented commands are ones the program accepts | `unit/test_release_gate.py::test_every_documented_command_is_one_the_program_accepts` |

## Synthetic-tested only

Works on invented documents, which were written by the same hand as the program. Real filings can differ.

| Id | What | Evidence |
|---|---|---|
| S1 | Six companies from one collection to a briefing | `integration/test_bridge.py::test_six_companies_from_one_collection_to_validated_figures` |
| S2 | Taxonomies resolve from local documents only, and what is missing is refused | `unit/test_filing_taxonomy.py`, `unit/test_taxonomy_hardening.py` |
| S3 | Metrics agree with an independent calculation: long years, year-to-date, restatements, splits, signs, missing reports | `integration/test_financial_challenge.py` |
| S4 | A bank gets no metric of an ordinary company | `integration/test_financial_challenge.py::test_a_bank_gets_no_metric_of_an_ordinary_company` |
| S5 | Figures reconcile with printed pages, and a wrong one is found | `integration/test_validation.py`, `integration/test_validated_figures.py` |
| S6 | Every claim of the briefing and the web pages leads to its filing | `integration/test_briefing.py`, `integration/test_api_product.py::test_every_claim_leads_to_filings` |
| S7 | The campaign fits the budget: 451 attempts for 97 invented filings | `unit/test_spike_a_budget.py::test_a_campaign_that_fits_is_not_closed_by_its_dearest_filings` |
| S8 | Model answers are checked against the fact sheet. No model was called | `unit/test_reasoning.py`, `integration/test_briefing.py::test_supported_claims_are_stored_and_the_rest_dropped` |
| S9 | The NVIDIA pilot: 30 requests, limits of 40 and 50 MB, and its figures over a split, a 14-week quarter and a restated comparative | `unit/test_spike_a_pilot.py`, `integration/test_nvda_pilot.py` |
| S11 | Six companies side by side: one calendar quarter, limits, a bank never put through industrial formulas, opposite moves, developments | `integration/test_cross_company.py::test_a_bank_is_not_put_through_the_formulas_of_a_manufacturer` |
| S12 | The Anthropic SDK against a server in memory: the request, refusals, errors, no credentials. No live call has been made | `unit/test_llm_gateway.py::test_without_credentials_nothing_is_sent` |
| S15 | A past week uses no amount that was filed later | `integration/test_cross_company.py::test_a_value_waits_for_the_last_filing_it_needs` |
| S16 | Many pages loaded at once are all answered | `integration/test_api_product.py::test_many_pages_at_once_all_get_an_answer` |
| S13 | A wrong fiscal year on a cover page stops the report until the correction is written down in `config/fiscal_labels.yaml` | `integration/test_pipeline.py::test_a_wrong_fiscal_year_on_the_cover_is_refused_until_a_correction_is_written` |
| S14 | A tag chosen for one company is never read for another | `integration/test_company_report.py::test_a_concept_chosen_for_one_company_is_not_read_for_another` |
| S10 | The plan for five companies beside NVIDIA: 13 quarters each, at most 480 requests and 100 MB a file | `unit/test_spike_a_pilot.py::test_the_five_companies_are_the_approved_ones_beside_nvidia` |

## Proved on real filings

NVIDIA's five and 13 each of five more companies, on 2026-12-28. The filings are not in the repository, so
no test repeats this; the numbers are in [company-onboarding.md](company-onboarding.md).

| Id | What |
|---|---|
| F1 | Real reports are read whole except for typed dimensions, whose amounts are left out and counted |
| F2 | NVIDIA: 254 amounts printed in the primary statements, and 387 cells of other tables, contradict nothing that is stored |
| F3 | NVIDIA: the order in which filings arrive does not change a value, and repeating a stage adds nothing |
| F4 | The five others: 250 quarterly amounts, read a second time from the raw files by separate code, equal the stored ones |
| F5 | The five others: the four quarters add up to the annual report in 100 of 104 cases. The other four are Oracle's and differ by 1 million dollars |
| F6 | Loading five companies changed no fact or metric of NVIDIA |

## Awaiting real source data

| Id | What | Settled by |
|---|---|---|
| D2 | Open extraction decisions: namespaces (D7, D9), dimension defaults (C7, D35), item types (D2). Every result stays provisional until then | The campaign's observations, then a reviewed code change |
| D3 | Whether the other fourteen companies use the mapped tags, signs and calendar. Settled for the six that are loaded | Their first `wi compute`, `wi coverage` and `wi validate` |
| D5 | Printed statements of the five companies beside NVIDIA, one 10-K and one 10-Q each | A person saves the pages |
| D6 | Thresholds of signals and trends. They were set without real data | Several real quarters |

## Awaiting independent human review

| Id | What | Who |
|---|---|---|
| R1 | A transcription from real pages. A program has read NVIDIA's; no person has | A person who has not seen the program's numbers |
| R2 | Approval of each mapping. All are `proposed` | The user, after real values agree |
| R3 | The review of that transcription | A second person |
| R6 | The notes on NVIDIA in `config/notes/NVDA.yaml`, written by an AI model | A person, against the pages they name |
| R5 | The code. Its reviews so far were made by the assistant that wrote it | Somebody else |

## Blocked by external configuration

| Id | What | Who |
|---|---|---|
| C1 | An authorization for each exact plan. Those of the NVIDIA pilot and of the five companies were given and used; the one of the six was not | Only the user |
| C4 | 20 GiB of free disk during the run | The user |
| C5 | An image from a trusted build. Local ones are never production-eligible, and there is no remote or CI run | The user |
| C6 | An API key for interpretations. The briefing works without | The user |

## Not implemented

| Id | What | Until then |
|---|---|---|
| N1 | Collecting new filings week by week, and for the other fourteen companies | Only the one campaign collects. A weekly briefing without new filings says so |
| N2 | Guidance, press releases, filing text and search, macro data | Only as notes written by hand in `config/notes/` |
| N3 | Detecting a change of basis that only one collected report shows | Documented in [product.md](product.md), limits |
| N4 | Growth adjusted for the length of a quarter, currency or acquisitions | Longer quarters are withheld, the rest is as reported |
| N5 | Checking who a transcriber or reviewer is | Names are taken as written |
