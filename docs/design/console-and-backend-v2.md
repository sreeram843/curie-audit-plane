# Console and backend v2 design

**Status:** Proposed, not implemented
**Date:** 2026-12-29
**Screens:** [Figma, console redesign v2](https://www.figma.com/design/X1YXiLc2B4TF6O8T0iJ3sa)
**Diagrams:** [FigJam, backend design v2](https://www.figma.com/board/8BXbabLTGLTi3gLx2VFAJg)

The hash chain, Merkle proof, signature, event names, stage mapping and content/proof separation stay as they are. This design fixes what surrounds them: who can see what, whether a decision is recorded completely, and whether the console tells a reviewer the truth.

## Problems this design fixes

Each was reproduced on 2026-12-29 against the working tree. Backend cases ran in a temporary data directory.

| # | Problem | Evidence |
|---|---|---|
| 1 | The console reports the last guardrail, not the worst. | 12 of 45 local transactions with guardrails show a milder result than their worst one. Four are already `COMPLETED`. |
| 2 | Modify does not record what the reviewer wrote. | `App.tsx` submits a fixed finding, "Reviewer-modified finding", with a fixed evidence ID. The comment becomes the summary. |
| 3 | The admin token is public to anyone who can reach the served console. | `VITE_CAP_AUTH_TOKEN` is compiled into `console/dist/assets/*.js`, which the API serves without authentication. |
| 4 | Investigators can read output they are denied. | `GET /output` returns 403, but `POST /replay` returns 200 with `original_output`. |
| 5 | A crash during review leaves a record that can never be sealed. | A failure between the human action and the proof returns 500. A retry returns 400, "already has a human disposition". The record stays `WAITING_FOR_REVIEW`. |
| 6 | Two reviewers deciding at once gives one of them a 500. | 15 of 15 concurrent pairs returned one 200 and one 500. The chain was not corrupted. |
| 7 | Unsealed records show Merkle and signature as "Pass". | `verifier.py` starts both flags as `True` when there is no batch. |
| 8 | Accepting a blocked output looks successful. | The API returns 200 with status `BLOCKED`, and the console shows "complete". It offers no way to supply an override policy. |
| 9 | A retried ingest creates a second transaction. | The same envelope sent twice produced two transaction IDs. |
| 10 | Identifier tokens can be reversed by guessing. | `opaque_identifier` uses a salt that is committed to the repository. |
| 11 | Access logging slows down with every read. | Each write loads the whole scope history. `GET /transactions` went from 1.0 ms to 4.7 ms after 1,500 calls. |
| 12 | Nobody can read the access log, and it names roles, not people. | There is no endpoint for it. Every reviewer is `reviewer@curie.local`. |

## Architecture

Keep the single FastAPI process, SQLite and the content-addressed file store. Nothing here needs a new service or database. Add four modules behind existing seams:

- **Sessions** replace the browser token. Sign-in sets an `HttpOnly`, `SameSite=Strict` cookie, and writes require a CSRF header. Producers and the CLI keep bearer tokens, now one per producer.
- **Unit of work** in `AuditStore` appends several events in one SQLite transaction.
- **Read index**, a rebuildable table for lists and the queue. The event chain stays the source of truth.
- **Seal recovery** runs at startup and finds records with a human action but no proof. It completes the ones whose chain verifies and reports the rest. It repairs records already stuck by problem 5.

## Rules the backend must enforce

1. **Worst result wins.** `ERROR`, then `BLOCK`, `WARN`, `PASS`. The server computes `worst_guardrail`; the console never derives it.
2. **A decision is all or nothing.** Human action, completion and proof commit together, or none do. Content is written first. An unreferenced content file after a rollback is harmless and can be swept.
3. **The reviewer decides on what they saw.** A review sends the chain head it was based on. If the head has moved, the API returns 409 with the recorded decision.
4. **Not checked is not passed.** Each check reports `VERIFIED`, `FAILED` or `NOT_RUN`. The existing booleans stay for one release.
5. **Output has one gate.** Any response containing output text requires the `output` permission. Without it, replay returns the classification and field digests only.
6. **One page view is one access entry.** The transaction page loads from one endpoint, not four.

## API changes

| Endpoint | Change |
|---|---|
| `POST /session`, `DELETE /session`, `GET /session` | New. Sign in, sign out, and return the person and their permissions. |
| `GET /transactions` | Add `queue`, `status`, `workflow`, `source`, `worst_guardrail`, `q`, `cursor` and `limit`. Return index rows and counts. |
| `GET /transactions/{id}/view` | New. Overview, events and flow in one response, with an `ETag` holding the chain head. |
| `POST /transactions/{id}/review` | Require `If-Match` and `Idempotency-Key`. Return 409 for a conflict and 422 for a blocked accept without an override. Require a comment for `MODIFY` and `REJECT`. |
| `POST /transactions/ingest` | Accept `Idempotency-Key`. Same key and body returns the original; same key with a different body returns 409. |
| `POST /transactions/{id}/verify` | Return per-check results, and store the run. |
| `POST /transactions/{id}/replay` | Apply rule 5. |
| `GET /access-events` | New, admin only. Filter by person, action, result, transaction and time. |

Errors use one shape: `code`, `message`, `request_id`. Error messages never contain clinical text.

## Data changes

The data model diagram shows the full set. All changes are additive, and existing events are never rewritten.

- `transaction_index` is built from existing events by a repeatable command.
- `access_head` holds the last sequence and hash per scope, so logging no longer reads history.
- `person`, `session`, `verification_run` and `idempotency_key` are new.
- Database triggers reject `UPDATE` and `DELETE` on both event tables. This catches mistakes; the hash chain remains the defence against someone with file access.
- New identifier tokens use HMAC-SHA-256 with a local key. Old tokens keep their old values, so the same subject will not match across the change.

## Screens

| Screen | Requirement | What changes |
|---|---|---|
| Review queue | FR-31, FR-35 | Replaces the unlabeled ID list. Sorted by worst guardrail, with the reason in words. |
| Review | FR-12, FR-13, FR-33 | Output, evidence, warnings and the decision share one view. |
| Modify | FR-14, FR-36 | Edits real fields beside the original. New findings without evidence are flagged. |
| Events | FR-28, FR-29, FR-30 | One table replaces the timeline and table that repeated each other. |
| Flow | FR-38, FR-39 | One block per recorded event, with a table beneath. |
| Integrity | FR-23, FR-34 | Six named checks, and a statement of what verification does not show. |
| Replay | FR-24, FR-36 | Model, human-modified and replay outputs side by side. |
| Access log | PRD acceptance 24 | New. |

The visual style follows the [Metriport dashboard](https://docs.metriport.com/medical-api/handling-data/ai-summaries): white sidebar with icons, white top bar, pale blue-grey canvas, rounded white cards, periwinkle-blue actions and pill tabs. Type is Inter, with DM Mono for IDs, hashes and JSON. The name and mark are Curie's own, not Metriport's.

The recorder tape is the shared element: one tick per event, taller when a check warned or failed, dashed when still open. It appears in the queue and on the review screen. Every status also carries a word and a symbol. Light and dark modes use the same tokens.

## Build order

Each phase ships on its own and starts with failing tests.

1. **Correctness and exposure (implemented 2026-12-29):** problems 1, 2, 4, 5, 6, 7 and 8. Small changes to the current console and API. `If-Match`, `Idempotency-Key`, required comments, replay field digests and startup seal recovery were left out: the first two arrive with phase 3, comments wait on decision 1, and no local record needed recovery.
2. **Identity:** sessions, named people, producer tokens, keyed identifiers. Problems 3, 10 and part of 12.
3. **Read model:** index, paging, single view endpoint, access log, ingest idempotency. Problems 9, 11 and 12.
4. **New console:** the Figma screens on the new endpoints.

Until phase 2 lands, use the console only on `127.0.0.1`.

## Not in scope

Multiple tenants, PostgreSQL, hosted key management, multi-transaction Merkle batches, live updates, real patient data and production EHR access.

## Decisions needed

1. **Should Modify and Reject require a reason?** The design says yes. The API currently accepts an empty comment.
2. **Should investigators see output during replay?** The design says no, matching the existing `output` permission.
3. **When should this land relative to the CMPB submission?** Phases 1 and 3 change capture and storage cost. Published numbers must stay tied to the frozen evaluation tag, or be measured again.
4. **What should Sankey width measure?** Each handoff currently always contains two records, so every band has the same width. Bytes or tokens would vary, and FR-39 allows either.
