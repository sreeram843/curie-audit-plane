from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from curie_audit_plane import weights_hash
from curie_audit_plane.adapters.factory import (
    completer_from_settings,
    hosted_service,
    model_available,
)
from curie_audit_plane.adapters.model_details import SAVED_WEIGHTS, WeightsFingerprint
from curie_audit_plane.adapters.timestamp import TimestampService
from curie_audit_plane.chat import ChatModel, ChatService
from curie_audit_plane.config import Settings, settings
from curie_audit_plane.evaluation.cohort import (
    MAX_COHORT_SIZE,
    MIN_COHORT_SIZE,
    generate_synthetic_cohort,
)
from curie_audit_plane.evaluation.figure import render_cohort_metrics_svg
from curie_audit_plane.evaluation.report import build_evaluation_report
from curie_audit_plane.evaluation.study import run_cohort_study
from curie_audit_plane.integrity.checkpoint import CheckpointError, Checkpoints, TimestampError
from curie_audit_plane.integrity.signing import generate_keypair
from curie_audit_plane.models.enums import HumanActionStatus, VerificationStatus
from curie_audit_plane.pipeline import Pipeline, PipelineServices
from curie_audit_plane.store.audit import AuditStore
from curie_audit_plane.store.content import ProtectedContentStore


def _pipeline() -> Pipeline:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.signing_key_path.parent.mkdir(parents=True, exist_ok=True)
    if settings.signing_key_path.exists() and settings.verifying_key_path.exists():
        private_key = settings.signing_key_path.read_bytes()
        public_key = settings.verifying_key_path.read_bytes()
    else:
        private_key, public_key = generate_keypair()
        settings.signing_key_path.write_bytes(private_key)
        settings.verifying_key_path.write_bytes(public_key)
        settings.verifying_key_path.chmod(0o644)
        settings.signing_key_path.chmod(0o600)
    return Pipeline(
        PipelineServices(
            audit=AuditStore(settings.audit_db_path),
            content=ProtectedContentStore(settings.protected_dir),
            private_key=private_key,
            public_key=public_key,
            key_id="cap-dev-key",
        ),
        completer=completer_from_settings(settings),
    )


def chat_models(services: PipelineServices, cfg: Settings) -> list[ChatModel]:
    """The models a visitor can choose: the chat's own, then the local one if that is different.

    Same stores and keys. Only the chat's own may be hosted; the local one refuses an outside address.
    """
    own = cfg.for_chat()
    outside = hosted_service(own)
    models = [
        ChatModel(
            "hosted" if outside else "local",
            outside or cfg.llm_label,
            Pipeline(services, completer=completer_from_settings(own, allow_hosted=True)),
            lambda: model_available(own, allow_hosted=True),
            outside_service=outside,
        )
    ]
    if outside and cfg.llm_provider == "openai_compatible":
        models.append(
            ChatModel(
                "local",
                cfg.llm_label,
                Pipeline(services, completer=completer_from_settings(cfg)),
                lambda: model_available(cfg),
            )
        )
    return models


def _chat(pipeline: Pipeline) -> ChatService:
    return ChatService(pipeline, settings.chat_db_path, models=chat_models(pipeline.services, settings))


def _fingerprint_model(model: str, folder: str, host: str | None) -> None:
    if host:
        # The script goes over standard input, so nothing is installed or left on the other machine.
        done = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "--", host, f"python3 -I - {shlex.quote(folder)}"],
            input=Path(weights_hash.__file__).read_text(encoding="utf-8"),
            capture_output=True,
            text=True,
            timeout=600,
        )
        if done.returncode:
            sys.exit(f"Could not read the model files: {(done.stderr or '').strip()[-300:]}")
        taken = WeightsFingerprint.model_validate_json(done.stdout)
    else:
        taken = WeightsFingerprint.model_validate(weights_hash.fingerprint(folder))
    path = settings.model_weights_path
    saved = SAVED_WEIGHTS.validate_json(path.read_bytes()) if path.exists() else {}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(SAVED_WEIGHTS.dump_json({**saved, model: taken}, indent=1) + b"\n")
    print(f"{model}: {taken.file_count} files, {taken.size_bytes} bytes, sha256:{taken.files_sha256}")


def _checkpoints() -> Checkpoints:
    if settings.timestamp_ca_file is None:
        sys.exit("Set CAP_TIMESTAMP_CA_FILE to the timestamp service's root certificate.")
    return Checkpoints(
        settings.checkpoint_dir,
        AuditStore(settings.audit_db_path),
        TimestampService(settings.timestamp_url, settings.timestamp_ca_file),
    )


def _make_checkpoint() -> int:
    if not settings.timestamp_url:
        sys.exit("No timestamp service is set, so nothing was sent. See CAP_TIMESTAMP_URL in .env.example.")
    try:
        made = _checkpoints().create()
    except (CheckpointError, TimestampError) as exc:
        sys.exit(str(exc))
    if made is None:
        print("Nothing new since the last checkpoint.")
    else:
        print(f"Checkpoint {made.statement.number} covers {len(made.entries)} records and access logs. Copy it to another place.")
    return 0


def _verify_checkpoints(copies: Path | None) -> int:
    try:
        report = _checkpoints().verify(copies)
    except CheckpointError as exc:
        sys.exit(str(exc))
    print(report.status.value)
    for problem in report.problems:
        print(f"- {problem}")
    for number, at in report.stamped:
        print(f"Checkpoint {number}: stamped {at:%Y-%m-%d %H:%M:%S} UTC")
    print(f"New or grown since the last checkpoint: {report.uncovered}")
    return 0 if report.status == VerificationStatus.VERIFIED else 1


def _ssh_host(value: str) -> str:
    if value.startswith("-"):
        raise argparse.ArgumentTypeError("not a host name")
    return value


def _cohort_size(value: str) -> int:
    size = int(value)
    if not MIN_COHORT_SIZE <= size <= MAX_COHORT_SIZE:
        raise argparse.ArgumentTypeError("encounters must be between 1 and 1000")
    return size


def _repetition_count(value: str) -> int:
    count = int(value)
    if not MIN_COHORT_SIZE <= count <= MAX_COHORT_SIZE:
        raise argparse.ArgumentTypeError("repetitions must be between 1 and 1000")
    return count


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="curie-audit-plane")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="Run the synthetic FHIR fixture transaction")
    run.add_argument("--action", choices=["ACCEPT", "MODIFY", "REJECT"], default="ACCEPT")
    evaluate = sub.add_parser("evaluate", help="Run the reproducible paper evaluation")
    evaluate.add_argument("--output-dir", type=Path, default=Path("evaluation-results"))
    evaluate.add_argument("--encounters", type=_cohort_size, default=50)
    evaluate.add_argument("--repetitions", type=_repetition_count, default=1)
    sub.add_parser("chat-samples", help="Record the public sample audits with the configured model")
    sub.add_parser("setup", help="Generate local bearer tokens into .env")
    weigh = sub.add_parser("fingerprint-model", help="Save a fingerprint of a local model's files")
    weigh.add_argument("model", help="Model ID, as the model server lists it")
    weigh.add_argument("folder", help="Folder that holds the model files")
    weigh.add_argument("--host", type=_ssh_host, help="Read the folder on this machine over SSH")
    sub.add_parser("checkpoint", help="Fingerprint every record and have the timestamp service sign it")
    check = sub.add_parser("verify-checkpoints", help="Compare the records with every checkpoint")
    check.add_argument("--copies", type=Path, help="Folder with checkpoint copies kept elsewhere")
    serve = sub.add_parser("serve", help="Start the local API")
    serve.add_argument("--host", default=settings.host)
    serve.add_argument("--port", type=int, default=settings.port)
    public = sub.add_parser("serve-chat", help="Start only the chart chat, for a public tunnel to reach")
    public.add_argument("--port", type=int, default=8096)
    args = parser.parse_args(argv)
    if args.command == "setup":
        from curie_audit_plane.auth import write_generated_local_tokens

        write_generated_local_tokens(Path(".env"))
        print("Generated local admin, console and chat tokens in .env. Restart the API and both web apps. Do not commit .env.")
        return 0
    if args.command == "fingerprint-model":
        _fingerprint_model(args.model, args.folder, args.host)
        return 0
    if args.command == "checkpoint":
        return _make_checkpoint()
    if args.command == "verify-checkpoints":
        return _verify_checkpoints(args.copies)
    if args.command == "evaluate":
        args.output_dir.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="curie-evaluation-") as temp_dir:
            private_key, public_key = generate_keypair()
            pipeline = Pipeline(
                PipelineServices(
                    audit=AuditStore(Path(temp_dir) / "audit.sqlite"),
                    content=ProtectedContentStore(Path(temp_dir) / "protected"),
                    private_key=private_key,
                    public_key=public_key,
                    key_id="evaluation-key",
                ),
                completer=completer_from_settings(settings),
            )
            cohort_paths = generate_synthetic_cohort(
                pipeline.fixture_path,
                Path(temp_dir) / "cohort",
                count=args.encounters,
            )
            study = run_cohort_study(pipeline, cohort_paths, repetitions=args.repetitions)
            report = build_evaluation_report(pipeline, cohort_study=study)
            (args.output_dir / "evaluation-report.json").write_text(
                json.dumps(report.to_json_dict(), indent=2) + "\n",
                encoding="utf-8",
            )
            (args.output_dir / "evaluation-metrics.csv").write_text(
                report.to_csv(),
                encoding="utf-8",
            )
            (args.output_dir / "evaluation-cohort-metrics.svg").write_text(
                render_cohort_metrics_svg(study.to_json_dict()),
                encoding="utf-8",
            )
            pipeline.close()
        print(f"Evaluation report: {args.output_dir / 'evaluation-report.json'}")
        print(f"Evaluation metrics: {args.output_dir / 'evaluation-metrics.csv'}")
        print(f"Evaluation figure: {args.output_dir / 'evaluation-cohort-metrics.svg'}")
        return 0

    pipeline = _pipeline()
    if args.command == "run":
        result = pipeline.run_transaction(
            human_action=HumanActionStatus(args.action),
            actor="reviewer@curie.local",
        )
        print(result.transaction.transaction_id, result.transaction.status.value)
        print("verification", result.verification.status.value)
        return 0
    if args.command == "chat-samples":
        chat = _chat(pipeline)
        try:
            print("Recorded samples:", ", ".join(chat.create_samples()))
        finally:
            chat.close()
        return 0
    if args.command == "serve-chat":
        import uvicorn

        from curie_audit_plane.api.chat_app import create_chat_app

        chat = _chat(pipeline)
        try:
            app = create_chat_app(chat, settings.chat_token)
            # The tunnel connects from this computer. No access log: it would list visitors' record IDs.
            uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False, server_header=False)
        except ValueError as exc:
            sys.exit(str(exc))
        finally:
            chat.close()
        return 0
    if args.command == "serve":
        import uvicorn

        from curie_audit_plane.api.app import create_app
        from curie_audit_plane.fhir.mimic_demo import MimicDemo

        demo = MimicDemo(settings.mimic_demo_dir) if settings.mimic_demo_dir else None
        chat = _chat(pipeline) if settings.chat_token else None
        uvicorn.run(create_app(pipeline, demo=demo, chat=chat), host=args.host, port=args.port)
        return 0
    return 1


app = main

if __name__ == "__main__":
    raise SystemExit(main())
