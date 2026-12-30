# Handoff, 2026-12-29

For whoever picks this up next, in Cursor or elsewhere. Read `AGENTS.md` first; its safety rules apply.

## Where things stand

Branch `feat/chart-chat`, started from `papers/cmpb-submission`. **Nothing from this work is pushed or deployed.** The folder also holds uncommitted paper edits under `papers/jbhi/`; do not mix them into a commit with this work.

- `web/`: patient chart with a floating AI chat, an audit page for each answer and My activity. No login. Three invented patients.
- `/chat` API (`chat.py`, `api/chat_routes.py`): queue, limits, one browser sees only its own records, text deleted after 7 days.
- Records are sealed without a person and always say "Not reviewed by a person". The reviewed clinical path still needs a person.
- Code works out what is out of range, and fills most of the summary and handoff note. The model writes one part of each.
- The medication check was removed because it was never right. Old records of it still open.
- The chat has a switch between DeepSeek (`deepseek-flash`, the default) and the local MedGemma. If one is down, it offers the other but never switches by itself.
- The chat was scored on DeepSeek. Both question sets were run on it twice.

Tests: 456 backend, 62 web, 33 console, all passing.

## DeepSeek setup

The key goes after `CAP_CHAT_LLM_API_KEY=` in `.env`. The owner adds it. Never paste it into a chat or commit it. Restart the API after any change.

`.env` already has the address and `deepseek-flash`. With no key, the chat says DeepSeek is unavailable and offers the local model. To use the local model instead, empty `CAP_CHAT_LLM_BASE_URL`.

DeepSeek stores prompts in China, and its privacy policy allows training on them. Whether API use is treated differently was not confirmed. Only the chart chat, with invented patients, may use it; the code refuses other prompts. Keep that rule.

## Run it

```bash
.venv/bin/curie-audit-plane serve        # API, port 8080
cd web && npm run dev                    # chart and chat, port 5180
cd console && npm run dev                # staff console, port 5173
```

The local model is MedGemma 1.5 4B in LM Studio on the Mac mini. It is reached through an SSH tunnel at `http://127.0.0.1:11234/v1`, model `medgemma-1.5-4b-it-mlx`. `.env` points there, so the tunnel has to be running. The chat uses DeepSeek.

```bash
.venv/bin/pytest -q && .venv/bin/ruff check src tests
cd web && npx vitest run && npx tsc --noEmit -p .
cd console && npx vitest run
```

Answer quality, about 5 minutes each on the local model:

```bash
.venv/bin/python tests/quality/run.py out-1.json
.venv/bin/python tests/quality/run.py out-2.json questions_new tests/quality/patients_new.json
```

## Answer quality

DeepSeek, newer questions: 30 of 31 right after the last fixes, 1 wrong with no warning.

MedGemma, same questions: 19 of 31 right, 2 incomplete, 10 wrong. Only 3 of the 10 wrong answers showed a warning. Every verdict is in `docs/chat-answer-quality.md`. Claude judged them, not a clinician.

## Still open

- The handoff To do list can still miss an oddly worded task (`_TASK_RE` in `fhir/trends.py`). It would still appear under Assessment, and the chat says to read the notes.
- Nothing warns when an answer gives a trend for a result with one reading, or says a result 'normalized' when it was never abnormal.
- With MedGemma, the vitals review was wrong for both new patients. DeepSeek got both right.
- With MedGemma, free questions accept false premises. DeepSeek corrected all of them.
- MedGemma sometimes returns a reply that cannot be used. Cause not found.
- Local records carry a fingerprint of the model files. Take it again after changing a model: `curie-audit-plane fingerprint-model MODEL FOLDER --host HOST`. DeepSeek offers none.
- On 2026-12-29 the Mac mini listed `medgemma-1.5-4b-it-mlx`, not the `medgemma-1.5-4b-it-base` that was tested.
- Outside timestamps are built and tested with a local throwaway service only. The owner still has to choose a real service, how often to run, and where copies go. See `docs/design/outside-timestamp.md`.
- Both question sets have now been seen. Write a new one before judging the next change.

## Decisions already made by the owner

- No login, invented patients only, no human approval in the chat, audit storage on the Mac mini.
- Later hosting on Vercel. **Publishing needs a separate go-ahead.** The pieces are built and tried on one computer: `docs/deploy.md`.
- Prompt versions that have been recorded are never edited. Add a new version, so old records replay.
- Browser checks go through IronBee DevTools (`.cursor/rules/ironbee-devtools-use.mdc`).
