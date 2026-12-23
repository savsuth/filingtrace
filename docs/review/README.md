# SEC Spike A: independent review package

This package prepares the SEC Spike A implementation for an engineering and security review
by someone who did not write it. It is review material only and is not part of the
release.

## State on 2026-12-22

| Item | State |
|---|---|
| Base commit | `00566fe8c040206970f0bb64b9050767788571df`, branch `master` |
| Implementation | Uncommitted: 135 changed or new entries (`scope-and-inventory.md`) |
| Classification | **CONDITIONALLY READY**, unchanged since the release review of 2026-12-21 |
| SEC requests made | None |
| Authorization | None exists; `WI_SEC_USER_AGENT` is not set |
| Real ledger | None exists |
| Collection stages | Neither has run |
| Docker images | `weekly-intel-backend:release-check` built from this code on 2026-12-22 (38.9 GiB free afterwards, above the 20 GiB floor); `deploy/verify-image.sh` and `deploy/verify-edgar.sh` (offline) passed. Existing images and containers untouched. Real execution in a container is not supported (I-4) |
| Code changes since the release review | The fixes for F-1 to F-3 and A-1 (10 files), then for I-1 to I-3 (6 changed files and 1 new test file), and the I-4 warning in `deploy/compose.sec.yaml` and `real-execution.md`. Listed in `scope-and-inventory.md` section 5. Every other entry matches the checksums recorded after the release review |
| Adversarial self-audit | `adversarial-audit.md`: one High defect found and fixed (A-1), five open Low or Medium findings. A self-audit, not an independent review |
| Final integrity investigation | `final-integrity-investigation.md`: I-1 (High) and I-2, I-3 (Low) found and fixed; I-4 (High): a container does not reliably see the host's ledger appends, so real execution is host-only. A self-investigation, not an independent review |
| Final hardening | H-1 `F_FULLFSYNC` on macOS with no weaker fallback; H-2 head-first appends (closes L-16); H-3 no followed links (`limitations.md` section 1c). Start with `independent-review-handoff.md` |
| Release-candidate review | `release-candidate-assessment.md`: ready for an independent reviewer with host-only scope; R-1 found and fixed. Not ready for real collection |

## Identifying the reviewed implementation

The implementation is `00566fe` plus the files listed in `release-manifest.sha256`, with
exactly those contents. The manifest's own SHA-256 is recorded outside it (in the handoff
that accompanies this package), because a file cannot contain its own hash.

Those contents are commit `8beea83`; check the manifest against that commit. It is deliberately
not regenerated for later work, which this package does not cover. `git diff --stat 8beea83`
shows what changed since.

Later states are recorded separately in `../review-2026-12-23/` and `../review-2026-12-23b/`.
They have not been reviewed independently, and nothing in this package vouches for them.

`reviewer-guide.md` section 1 shows how to check all three: the base commit, every file's
hash, and that no other file differs.

## Reading order

1. `independent-review-handoff.md`: a short overview for the reviewer, with commands.
2. `limitations.md`: what is still blocking, what was found, and what is accepted.
3. `architecture.md`: the eleven areas, each with the enforcing code and the tests that pin
   it.
4. `threat-model.md`: assets, actors, trust boundaries, failure modes, accepted risks.
5. `reviewer-guide.md`: commands to identify the code, run every suite (including under a
   guard that refuses any non-local connection), run the mutation suites, and try the
   CLI's refusals. None of it contacts SEC.
6. `scope-and-inventory.md`: the release scope, review tiers, and the complete change
   inventory.

## Contents

| Path | What it is |
|---|---|
| `README.md` | This index |
| `architecture.md` | Reviewer-oriented architecture |
| `threat-model.md` | Threat model |
| `reviewer-guide.md` | Procedures and recorded results |
| `limitations.md` | Findings F-1 to F-3, A-1, I-1 to I-3, H-1 to H-3 and R-1 (resolved), I-4 (open), blockers BA and BC, limitations L-1 to L-17 |
| `scope-and-inventory.md` | Release scope and inventory |
| `adversarial-audit.md` | The implementing agent's adversarial self-audit |
| `independent-review-handoff.md` | Start here: what is implemented, tested and not tested, blockers, commands |
| `release-candidate-assessment.md` | The release-candidate verdict and the evidence behind each claim |
| `final-integrity-investigation.md` | The implementing agent's final journal and ledger integrity investigation (O-1 to O-5) |
| `release-manifest.sha256` | SHA-256 of every release-scope file and every other file in this package |
| `tools/loopback_only/sitecustomize.py` | Test-time network guard |
| `mutation/mut2.py`, `mut3.py`, `mut4b.py`, `mut5.py`, `mut6.py`, `mut7.py` | Mutation harnesses |

## Relation to the existing documents

`docs/spikes/real-execution.md` and `docs/spikes/spike-a-execution.md` are the design
records, written during implementation, and are part of the release scope. This package
condenses them for a reviewer and re-checks each claim against the code. The re-check found
three small issues, F-1 to F-3. They were then fixed, each with regression tests and
mutants.
