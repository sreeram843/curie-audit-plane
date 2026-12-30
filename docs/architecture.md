# Curie Audit Plane Architecture

## Purpose

Curie Audit Plane is a shared provenance boundary for clinical AI workflows. Its first prototype observes one synthetic FHIR-to-LLM transaction and makes the observable basis of that transaction reconstructable and tamper-evident.

The plane is not the FHIR server, the LLM, the clinical decision-support engine, or the human review authority. It records what those systems did, what artifacts they exchanged, what safeguards reported, and what the reviewer decided.

## First transaction flow

```text
Synthetic FHIR bundle / fixture repository
        |
        v
Input manifest + authorized resource read
        |
        v
Context builder
  - filtering and normalization
  - ordered context assembly
  - transformation manifests
        |
        +-----------------------> Protected clinical-content store
        |                           - context payload
        |                           - model request/response
        |                           - reviewer-modified text
        v
RAG retrieval and tool adapters
        |
        v
LLM adapter + model/prompt manifest
        |
        v
Structured output + rationale schema
        |
        v
Guardrail engine
        |
        v
Reviewer UI: ACCEPT / MODIFY / REJECT
        |
        v
Typed audit events
        |
        v
Canonical JSON -> SHA-256 event hashes -> transaction chain
        |
        v
Merkle batch root -> Ed25519 signature -> independent verifier
        |
        +-----------------------> Audit console
        |                           - timeline and tables
        |                           - JSON inspector
        |                           - Sankey with tabular fallback
        |                           - verification and replay views
        v
FHIR Provenance / AuditEvent projection
```

## Storage boundary

The protected clinical-content store contains payloads that may contain clinical information. The append-oriented audit store contains only the minimum metadata required to correlate, verify, and authorize reconstruction:

- event IDs, transaction IDs, sequence numbers, timestamps, and statuses;
- schemas, producer versions, model/prompt manifests, and policy versions;
- opaque protected-content references;
- evidence, tool, and output identifiers;
- content digests and integrity links;
- Merkle roots, signature metadata, and verification results.

Hashes and timestamps are still sensitive metadata. They are subject to access control, retention, and disclosure policy. A digest does not automatically make data anonymous or satisfy deletion obligations.

## Event sequence

The minimum successful sequence is:

1. `TRANSACTION_STARTED`
2. `FHIR_INPUT_MANIFESTED`
3. `TRANSFORMATION_RECORDED`
4. `CONTEXT_COMMITTED`
5. `EVIDENCE_RETRIEVED` (when retrieval is enabled)
6. `TOOL_CALLED` / `TOOL_COMPLETED` (when tools are enabled)
7. `MODEL_EXECUTED`
8. `STRUCTURED_OUTPUT_RECORDED`
9. `GUARDRAIL_EVALUATED`
10. `HUMAN_ACTION_RECORDED`
11. `INTEGRITY_PROOF_COMMITTED`
12. `TRANSACTION_COMPLETED`

Failed, blocked, incomplete, and tampered transactions remain visible with explicit status and missing-event information.

## Integrity model

Each event is canonically serialized before hashing. Events in one transaction link through `previous_event_hash` and a transaction root. The design supports Merkle trees over completed transaction roots, but the current measured pipeline places one transaction root in each Merkle envelope and signs that root with Ed25519. Multi-transaction batch assembly is not implemented end to end. An independent verifier checks:

1. canonical serialization and each event hash;
2. sequence order and previous-hash links;
3. transaction root calculation;
4. Merkle inclusion proof;
5. signature validity and key identity;
6. required-event completeness and protected-content references.

This provides tamper evidence and provenance verification. It does not prove that the clinical output is correct, that the model is unbiased, or that a compromised signing key was honest before compromise.

Because the key and the records share a computer, whoever controls it could rewrite a record and seal it again. Outside timestamps close that gap once a service is set and copies are kept elsewhere: `curie-audit-plane checkpoint` fingerprints every record and access log and has an RFC 3161 service sign the fingerprint. Design, limits and settings: `docs/design/outside-timestamp.md`. Off by default; no service has been chosen.

## UI information architecture

The prototype console should have four primary surfaces:

| Surface | Purpose |
|---|---|
| Transaction overview | Show lifecycle status, integrity status, event counts, and missing/failed events. |
| Event explorer | Show a timeline, sortable event table, formatted/raw JSON, and linked detail tables. |
| Flow and evidence | Show recorded artifact flow through an interactive Sankey and evidence links. React Flow provenance graph is deferred. |
| Verification and replay | Show chain/Merkle/signature checks and compare original, modified, and replay outputs. |

The Sankey edge width must represent a declared measure such as artifact count, bytes, or tokens. It must be labeled as recorded flow, not causal influence. Edges link only consecutive handoff records between adjacent stages, not the union of every event on the source and target nodes. Every visual view needs a tabular fallback and text-based status labels.

## Curie integration boundaries

- `curie-fhir` is the first adapter and supplies the initial FHIR ingestion, context, retrieval, model, validation, and review workflow.
- `curie-prediction-pipeline` is a later adapter for deterministic event-time alerts, rule bundles, evidence IDs, and post-alert narratives. The audit plane must not move the LLM into the alert-firing path.
- `curie-gateway` is a later security/access adapter for tenant registration, token, certificate, and proxied FHIR request events.
- `personal-ai` may inform frontend interaction patterns, but its generic chat workflow is not the clinical audit contract.

## Implemented in this repository

- Event contract uses PRD dotted names (`transaction.started`). Architecture `TRANSACTION_STARTED` names are documentation aliases.
- Python modular monolith: SQLite audit store, SHA-256 content store, FastAPI, deterministic stub plus optional local OpenAI-compatible adapter (LM Studio), React/Vite console.
- Integrity: canonical JSON, event chain, RFC 6962-style Merkle promotion of unpaired nodes, Ed25519. Proof verification checks transaction IDs, roots, inclusion index, inclusion path, leaf, signature, and key identity. Multi-leaf proofs are unit-tested, while the measured transaction path uses a one-leaf envelope.
- UI/export/replay access events are stored in a separate append-only access-audit stream keyed by `transaction_id`, hash-chained independently of the clinical transaction. Collection-level operations that have no transaction ID (transaction list and protected-content reads) use the documented global scope `access-scope:global`. Denied 401/403 attempts are recorded with the authenticated principal when it can be resolved, otherwise `anonymous` / `unauthenticated`. The clinical proof is not extended after `integrity.proof_committed`; appending to a sealed clinical chain is rejected.
- A human decision, its completion event, the integrity proof and the final status commit in one SQLite transaction (`AuditStore.unit_of_work`). Only `WAITING_FOR_REVIEW` and `BLOCKED` transactions accept a decision. A later one gets 409 with the recorded decision, and accepting a blocked output without an override policy gets 422.
- `VerificationReport.checks` reports each check separately and uses `NOT_RUN` for a check that had nothing to verify. The older `*_ok` flags stay `true` in that case. Replay returns output text only to roles with the `output` permission.
- Prototype authorization is fail-closed: bearer tokens are generated locally by `curie-audit-plane setup` into gitignored `.env` (`CAP_ADMIN_TOKEN`, optional `CAP_REVIEWER_TOKEN` / `CAP_INVESTIGATOR_TOKEN`, and matching `VITE_CAP_AUTH_TOKEN`). `.env.example` keeps empty placeholders. Request bodies cannot set actor or role. Protected content is admin-only. Structured output is omitted from list, detail, run, and review responses. `GET /transactions/{id}/output` requires the separately audited `output` permission (`reviewer`, `admin`). Content references are resolved under the content root and digest-checked during verification.
- Research export includes de-identified clinical pipeline events and a verification summary. It excludes access-audit events, administrative events, raw payloads, reviewer comments, and direct identifiers. Clinical export requires `export` (`investigator`, `admin`). Export includes structured output only when the principal also has `output`; investigators receive `output: null`. When output is included, a second access-audit event with action `output` is recorded. Missing transaction reads are access-audited with result `missing` before the 404 response.
- Conceptual `curie-fhir` adapter via FHIR R4 synthetic fixtures; no runtime import of `curie-fhir`.
- Canonical event-to-stage mapping lives in `contracts/event-stages.json` and is shared by Sankey, console filters, and backend views.

- Encounter questions: `POST /transactions/ask` runs one question over one encounter from the open MIMIC-IV FHIR demo (`CAP_MIMIC_DEMO_DIR`, off when unset). The loader caps what the model sees and records available and included counts on `context.manifest.created`. The question is joined to the records by the `bind_question` transformation, so one context digest covers both; its text stays in the protected-content store. `citation_known.v1` checks that every cited ID was supplied to the model, and `citation_values.v1` warns when a number in a finding is absent from the records it cites. Neither shows that the answer is right.
- Chart chat (`web/`, `/chat`, on when `CAP_CHAT_TOKEN` is set): anyone can ask about an invented patient or run one of three workflows. Each turn is an ordinary transaction that declares `human_review: NOT_REQUIRED` in its first event and is sealed right after the guardrails. The verifier drops the human-action requirement only for records that declare this under the hash chain.
  - Input: names and patient numbers are removed. Repeated readings become one computed line each, so the model reports a trend rather than working it out. Code also states what is out of range now, the full medicine list and a missing allergy entry (`trends.v4`).
  - Extra guardrails: `treatment_advice.v1` blocks and withholds the answer; `trend_direction.v1`, `medication_known.v1`, `range_claim.v1` and `allergy_claim.v1` warn. All are text rules and can miss or over-match.
  - Visitors: a random HttpOnly cookie, stored only as a hash, scopes records to one browser. Clearing cookies resets a visitor's limit of 20 an hour; the total of 200 an hour and five waiting still applies.
  - Handoff note and chart summary: before the model runs, code fills every part the chart can answer, inside the fingerprinted context. The model writes only the handoff's Situation or the summary's Overview. Each part is labelled with who wrote it. To do quotes note sentences worded like a task (a time, a team, "needs", "will", "due"). It can still miss one, and the chat says so.
  - Text: questions that look like they hold personal details are refused and not stored. Names cannot be recognised. Question, context and answer text is deleted from the protected store on the first chat request after seven days; digests stay.
  - Model choice: with `CAP_CHAT_LLM_*` set to DeepSeek and a local model in `CAP_LLM_*`, visitors choose between them. Each question goes only to the model it names; if that model is down, the chat says so and offers the other. Nothing switches by itself, because that would send a question to an outside service without the visitor choosing it. Each model has its own queue.
  - Model: the local one, or DeepSeek through `CAP_CHAT_LLM_*`. Hosted endpoints are refused for every other prompt, so MIMIC demo records and the reviewed path cannot reach one. Thinking is turned off, and the chat tells visitors where questions go. DeepSeek keeps its own copy: the seven-day deletion covers this app only.
  - Model details: every answer from a model server also records what the provider says about the model (name, publisher, limits; for LM Studio also architecture, size, precision and file format) and about the reply (ID, version mark, why it stopped, cached and reasoning token counts). Only known fields are kept, with length limits. These are the provider's claims, sealed but not checked. Missing ones are listed in `not_provided`.
  - Weights fingerprint: no provider here sends one. For a local model, `curie-audit-plane fingerprint-model MODEL FOLDER [--host HOST]` reads the files and saves their SHA-256 digests in `data/model-weights.json`. New records carry it while the server reports the same total file size; otherwise they mark it out of date. It shows which files were in the folder when it was taken. It does not prove what the server loaded, and it misses a swap for files of the same size. DeepSeek has no equivalent.
  - Hosting (prepared, not online): `serve-chat` runs the chat routes alone for a tunnel to reach, and `web/api/proxy.ts` holds the token on Vercel. See `docs/deploy.md`.
  - Token: the web app's server holds the chat token. That role can reach `/chat` and nothing else.

## Deferred

Hosted cloud LLM providers, `curie-prediction-pipeline` and `curie-gateway` adapters, multi-transaction Merkle batch assembly, React Flow provenance graph, playback scrubber, SSE/live updates, production HSM/key rotation, and multi-tenant access control.
