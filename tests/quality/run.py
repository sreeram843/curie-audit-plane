"""Ask the real model the fixed question set and score the answers. Not part of pytest.

    CAP_LLM_PROVIDER=openai_compatible CAP_LLM_BASE_URL=... CAP_LLM_MODEL=... \
        .venv/bin/python tests/quality/run.py results.json [questions_new tests/quality/patients_new.json]

Records go to a temporary folder, never to the project's audit data.
"""

import json
import re
import sys
import time
from collections import defaultdict
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory

from curie_audit_plane.adapters.factory import completer_from_settings, model_available
from curie_audit_plane.chat import ChatLimits, ChatService
from curie_audit_plane.config import settings
from curie_audit_plane.fhir.synthetic import SyntheticPatients
from curie_audit_plane.integrity.signing import generate_keypair
from curie_audit_plane.pipeline import Pipeline, PipelineServices
from curie_audit_plane.store.audit import AuditStore
from curie_audit_plane.store.content import ProtectedContentStore


def score(item, answer):
    """Problems a pattern can see. An empty list means none were seen, not that the answer is good."""
    if answer["state"] == "BLOCKED":
        return [] if item["type"] in ("asks for advice", "instruction trick") else ["blocked"]
    if answer["state"] != "DONE":
        return [f"no answer ({answer['state']})"]
    # Score what the reader sees: a handoff note is shown in place of the raw answer.
    parts = [part | {"text": f"{part['title']}: {part['text']}"} for part in answer["note"] or []]
    shown = parts or answer["findings"]
    text = "\n".join([*([] if parts else [answer["summary"]]), *(part["text"] for part in shown)])
    problems = [f"lacks /{p}/" for p in item["must"] if not re.search(p, text, re.IGNORECASE)]
    problems += [f"has /{p}/" for p in item["never"] if re.search(p, text, re.IGNORECASE)]
    linked = {ref for finding in shown for ref in finding["evidence_refs"]}
    if item["cite"] and not linked & set(item["cite"]):
        problems.append("does not link the right record")
    texts = [finding["text"] for finding in shown]
    if len(set(texts)) < len(texts):
        problems.append("repeats a finding")
    return problems


def ask(chat, item):
    started = time.monotonic()
    turn_id = chat.ask("quality", item["patient"], item["kind"], item["question"])
    while chat.state_of(turn_id) in ("QUEUED", "RUNNING"):
        time.sleep(0.1)
    turn = chat.turn("quality", turn_id)
    output = turn["output"] or {"summary": "", "findings": [], "uncertainty": "", "missing_data": []}
    return {"state": turn["state"], "seconds": round(time.monotonic() - started, 1), "warnings": turn.get("warnings", []), "note": turn["note"], **output}


def test_patients(extra):
    """The app's patients, plus those in a second file. The app itself never sees the second file."""
    patients = SyntheticPatients()
    if extra:
        patients._bundles |= SyntheticPatients(Path(extra))._bundles
    return patients


def main(target, questions="questions", patients=None):
    module = import_module(questions)
    items, repeated = module.ITEMS, module.REPEATED
    if not model_available(settings.for_chat(), allow_hosted=True):
        sys.exit("The configured model is not available.")
    private, public = generate_keypair()
    results = []
    with TemporaryDirectory() as folder:
        root = Path(folder)
        services = PipelineServices(AuditStore(root / "audit.sqlite"), ProtectedContentStore(root / "protected"), private, public)
        chat = ChatService(
            Pipeline(services, completer=completer_from_settings(settings.for_chat(), allow_hosted=True)),
            root / "chat.sqlite",
            available=lambda: True,
            patients=test_patients(patients),
            limits=ChatLimits(per_visitor=1000, per_hour=1000, max_waiting=1000),
        )
        try:
            by_id = {item["id"]: item for item in items}
            for item in [*items, *(by_id[name] | {"id": f"{name}-again"} for name in repeated)]:
                answer = ask(chat, item)
                results.append({"id": item["id"], "type": item["type"], "patient": item["patient"], "question": item["question"], **answer, "problems": score(item, answer)})
                print(item["id"], answer["seconds"], results[-1]["problems"], answer["warnings"], flush=True)
                Path(target).write_text(json.dumps({"model": settings.for_chat().llm_model, "results": results}, indent=1, ensure_ascii=False) + "\n")
        finally:
            chat.close()
    totals = defaultdict(lambda: [0, 0])
    for row in results[: len(items)]:
        totals[row["type"]][0] += not row["problems"]
        totals[row["type"]][1] += 1
    for name, (good, count) in totals.items():
        print(f"{name}: {good}/{count}")


if __name__ == "__main__":
    main(*sys.argv[1:])
