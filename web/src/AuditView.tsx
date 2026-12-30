import { useMutation, useQuery } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { ApiError, type Audit, type Check, type Step, api } from "./api";
import { patientById } from "./chart";
import { Answer, NoteParts } from "./ChatPanel";
import { Link, Status, type Tone, localDate, localDateTime, plural } from "./ui";

export const CHECK_STATUS: Record<Check, [Tone, string]> = {
  VERIFIED: ["ok", "Verified"],
  INCOMPLETE: ["warn", "Incomplete"],
  FAILED: ["bad", "Failed"],
  TAMPERED: ["bad", "Tampered"],
  NOT_RUN: ["idle", "Not run"],
};
const PROOF: [string, string, string][] = [
  ["chain", "Steps are in order and unchanged", "Hash chain"],
  ["merkle", "Record matches its seal", "Merkle root"],
  ["signature", "Seal is signed by Curie", "Ed25519 signature"],
  ["content_refs", "Saved text matches its fingerprints", "Content references"],
  ["required_events", "No required step is missing", "Required events"],
];
const RULES: Record<string, string> = {
  "input.manifest.v1": "Chart records are listed",
  "context.bound.v1": "Text sent to the model is fingerprinted",
  "evidence.digest.v1": "Outside references are fingerprinted",
  "schema.v1": "Answer has the expected format",
  "evidence_refs.v1": "Findings link to records",
  "uncertainty.v1": "Answer states its limits",
  "phi_scan.v1": "No identifier pattern in the answer",
  "citation_known.v1": "Linked records exist",
  "citation_values.v1": "Numbers match the linked records",
  "trend_direction.v1": "Trends match the chart",
  "medication_known.v1": "Medicines are on the chart",
  "range_claim.v1": "Normal results aren’t called abnormal",
  "allergy_claim.v1": "“No allergies” only if the chart says so",
  "treatment_advice.v1": "No treatment advice",
  "policy.action.v1": "Answer may be shown",
};
const RESULT: Record<string, [Tone, string]> = {
  PASS: ["ok", "Passed"],
  WARN: ["warn", "Warning"],
  BLOCK: ["bad", "Blocked"],
  ERROR: ["bad", "Error"],
};

const STAGES = {
  start: ["transaction.started"],
  read: ["input.manifest.created", "transformation.applied"],
  sent: ["context.manifest.created", "model.requested"],
  answer: ["model.responded", "structured_output.validated"],
  checks: ["guardrail.completed"],
  end: ["transaction.completed", "integrity.proof_committed"],
  failed: ["transaction.failed"],
};
type Stage = keyof typeof STAGES;

function rows(audit: Audit) {
  const records = audit.steps.find((s) => s.details.item_count !== undefined)?.details.item_count;
  const model = audit.steps.find((s) => s.event_type === "model.requested")?.details;
  const findings = audit.steps.find((s) => s.details.finding_count !== undefined)?.details.finding_count;
  const text: Record<Stage, [string, string]> = {
    start: ["Question received", "One question or workflow about one patient"],
    read: ["Chart data read and trends worked out", records === undefined ? "" : `${plural(records, "record")}. Name and patient number left out.`],
    sent: ["Sent to the model", model ? `${model.model_details?.name ?? model.model_id}, prompt ${model.prompt_version}` : "No reply was recorded"],
    answer: ["Answer received, format checked", findings === undefined ? "" : plural(findings, "finding")],
    checks: ["Safety checks ran", "Rule-based text checks. They can miss mistakes."],
    end: ["Finished and sealed", "Any later change shows up when the record is verified"],
    failed: ["Stopped before an answer", "The model didn’t return a usable answer. The record was not sealed."],
  };
  const began = Date.parse(audit.steps[0].occurred_at);
  return (Object.keys(STAGES) as Stage[]).flatMap((stage) => {
    const steps = audit.steps.filter((step) => STAGES[stage].includes(step.event_type));
    if (!steps.length) return [];
    // Model events are written once the reply is in; these two hold the real moments.
    const at = (stage === "sent" && model?.requested_at) || (stage === "answer" && model?.responded_at) || steps[steps.length - 1].occurred_at;
    return [{ stage, steps, title: text[stage][0], detail: text[stage][1], seconds: Math.max(0, Date.parse(at) - began) / 1000 }];
  });
}

const range = (steps: Step[]) => {
  const first = steps[0].sequence + 1;
  const last = steps[steps.length - 1].sequence + 1;
  return first === last ? `${first}` : `${first}–${last}`;
};

const PROVIDERS: Record<string, string> = { deepseek: "DeepSeek, an outside AI service", lmstudio: "Local model server" };
const MISSING: Record<string, string> = {
  name: "full name",
  publisher: "publisher",
  architecture: "architecture",
  parameters: "size in parameters",
  format: "file format",
  quantization: "precision",
  size_bytes: "file size",
  context_window: "context window",
  weights_sha256: "fingerprint of the weights",
};
const STOPPED: Record<string, string> = { stop: "Finished normally", length: "Hit the length limit", content_filter: "Stopped by the provider’s filter" };
const tokens = (value?: number) => (value === undefined ? undefined : `${value.toLocaleString("en-US")} tokens`);
const joined = (parts: (string | false | undefined)[]) => parts.filter(Boolean).join(", ");

function Facts({ title, rows, note }: { title: string; rows: [string, string | undefined][]; note?: string }) {
  const known = rows.filter(([, value]) => value);
  if (!known.length) return null;
  return (
    <>
      <h3>{title}</h3>
      <dl className="facts">
        {known.map(([name, value]) => (
          <div key={name}>
            <dt>{name}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      {note ? <p className="small">{note}</p> : null}
    </>
  );
}

function ModelFacts({ step }: { step: Step }) {
  const { model_id, requested_model, provider_id, decoding_params: used, model_details: about } = step.details;
  return (
    <>
    <Facts
      title="Model"
      note={about ? "As described by the provider. Curie copies this down and can’t check it." : "This record holds no description from the provider."}
      rows={[
        ["Name", about?.name ?? model_id],
        ["Model ID", about?.name ? model_id : undefined],
        ["Asked for", requested_model !== model_id ? requested_model : undefined],
        ["Runs on", provider_id && (PROVIDERS[provider_id] ?? provider_id)],
        ["Publisher", about?.publisher],
        ["Architecture", about?.architecture],
        ["Weights", joined([about?.parameters && `${about.parameters} parameters`, about?.quantization, about?.format && `${about.format} file`, about?.size_bytes !== undefined && `${(about.size_bytes / 1e9).toFixed(1)} GB`])],
        ["Context window", tokens(about?.context_window)],
        ["Context loaded", tokens(about?.loaded_context)],
        ["Longest answer", tokens(about?.max_output_tokens)],
        ["Settings used", used && joined([used.temperature !== undefined && `Temperature ${used.temperature}`, used.thinking && `thinking ${used.thinking}`, used.max_tokens !== undefined && `up to ${tokens(used.max_tokens)}`])],
        ["Not provided", about?.not_provided?.map((name) => MISSING[name] ?? name).join(", ")],
      ]}
    />
    {about?.weights ? (
      <Facts
        title="Model files"
        note={
          about.weights.out_of_date
            ? undefined
            : "Taken by Curie from the files themselves. The model server still reported the same total size. It can’t show a swap for files of the same size."
        }
        rows={[
          ["Fingerprint", about.weights.out_of_date ? "Out of date. The model files may have changed since." : undefined],
          ...(about.weights.weights ?? []).map(({ name, sha256 }): [string, string] => [name, sha256]),
          ["All files together", about.weights.files_sha256],
          ["Taken", localDateTime(about.weights.measured_at)],
        ]}
      />
    ) : null}
    </>
  );
}

function ReplyFacts({ step }: { step: Step }) {
  const { reply, token_usage: usage } = step.details;
  const cached = usage?.cached_tokens ? ` (${usage.cached_tokens.toLocaleString("en-US")} from cache)` : "";
  return (
    <Facts
      title="Reply"
      rows={[
        ["Ending", reply?.finish_reason && (STOPPED[reply.finish_reason] ?? reply.finish_reason)],
        ["Tokens", usage?.prompt_tokens ? `${usage.prompt_tokens.toLocaleString("en-US")} read${cached}, ${(usage.completion_tokens ?? 0).toLocaleString("en-US")} written` : undefined],
        ["Thinking tokens", usage?.reasoning_tokens?.toLocaleString("en-US")],
        ["Provider’s version mark", reply?.system_fingerprint],
      ]}
    />
  );
}

function StageDetail({ audit, stage, steps }: { audit: Audit; stage: Stage; steps: Step[] }) {
  const patient = patientById(audit.patient_id)!;
  const gone = audit.text_deleted ? <p>This text was {audit.expires_at ? `deleted on ${localDate(audit.expires_at)}` : "deleted"}. The fingerprint stays.</p> : null;
  let body: ReactNode = null;
  if (stage === "start") body = gone ?? <p>{audit.question}</p>;
  if (stage === "read") body = <p>Repeated readings were joined into one line each, by fixed arithmetic. No model was involved.</p>;
  if (stage === "sent") {
    body = gone ?? (
      <>
        <h3>Question</h3>
        <p>{audit.question}</p>
        <h3>Records</h3>
        <ul className="sources">
          {audit.sources.map((source) => (
            <li key={source.id}>{source.label}</li>
          ))}
        </ul>
        {audit.facts.length ? (
          <>
            <h3>Worked out by code, not the model</h3>
            <ul className="sources">
              {audit.facts.map((fact) => (
                <li key={fact}>{fact}</li>
              ))}
            </ul>
          </>
        ) : null}
        {audit.note ? <p>The parts marked “Filled from the chart” were also written by code at this step.</p> : null}
      </>
    );
  }
  if (stage === "answer") {
    body = audit.withheld ? <p>A safety check blocked this answer, so its text isn’t shown.</p> : (gone ?? (audit.note ? <NoteParts note={audit.note} patient={patient} /> : audit.output ? <Answer output={audit.output} patient={patient} /> : null));
  }
  if (stage === "checks") {
    body = (
      <ul className="rows">
        {steps.map((step) => {
          const [tone, label] = RESULT[step.details.result ?? "ERROR"];
          return (
            <li key={step.sequence}>
              <div>
                <h3>{RULES[step.details.rule_id ?? ""] ?? step.details.rule_id}</h3>
                {step.details.result !== "PASS" ? <p>{step.details.message}</p> : null}
              </div>
              <Status tone={tone}>{label}</Status>
            </li>
          );
        })}
      </ul>
    );
  }
  if (stage === "end") body = <p>The last step holds the signed seal over everything before it.</p>;
  if (stage === "failed") body = <p>Nothing was shown to the visitor.</p>;
  const digest = [...steps].reverse().find((step) => step.digest)?.digest;
  return (
    <>
      {body}
      {steps.map((step) =>
        step.event_type === "model.requested" ? <ModelFacts key={step.sequence} step={step} />
        : step.event_type === "model.responded" ? <ReplyFacts key={step.sequence} step={step} />
        : null,
      )}
      {digest ? (
        <>
          <h3>Fingerprint</h3>
          <p className="mono digest">sha256:{digest}</p>
        </>
      ) : null}
      {!audit.text_deleted && audit.expires_at && (stage === "sent" || stage === "answer") ? (
        <p className="small">This text is deleted on {localDate(audit.expires_at)}. The fingerprint stays.</p>
      ) : null}
    </>
  );
}

export function ChecksStatus({ total, passed, warnings }: { total: number; passed: number; warnings: number }) {
  if (total === 0) return <Status tone="idle">Not run</Status>;
  if (passed + warnings < total) return <Status tone="bad">Answer blocked</Status>;
  if (warnings) return <Status tone="warn">{plural(warnings, "warning")}</Status>;
  return (
    <Status tone="ok">
      {passed} of {total} passed
    </Status>
  );
}

function save(id: string, record: object) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(record, null, 2)], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = `curie-audit-${id.slice(0, 8)}.json`;
  link.click();
  URL.revokeObjectURL(url);
}

export function AuditView({ id }: { id: string }) {
  const query = useQuery({ queryKey: ["audit", id], queryFn: () => api.audit(id) });
  const download = useMutation({ mutationFn: () => api.record(id), onSuccess: (record) => save(id, record) });
  const [chosen, setChosen] = useState<Stage | null>(null);
  const audit = query.data;

  if (!audit) {
    const missing = query.error instanceof ApiError && query.error.code.startsWith("not_");
    return (
      <div className="page">
        <p className="small">
          <Link to="/activity">My activity</Link> / Audit record
        </p>
        {query.isPending ? <p>Loading the record…</p> : (
          <>
            <h1>Audit record</h1>
            <p>{missing ? "This record isn’t available in this browser." : "The audit service can’t be reached. Records come back when it does."}</p>
            {missing ? null : (
              <button type="button" className="btn" onClick={() => query.refetch()}>
                Try again
              </button>
            )}
          </>
        )}
      </div>
    );
  }

  const stages = rows(audit);
  const selected = stages.find((row) => row.stage === chosen) ?? stages.find((row) => row.stage === "answer") ?? stages[stages.length - 1];
  const results = audit.steps.flatMap((step) => step.details.result ?? []);
  const [tone, label] = CHECK_STATUS[audit.verification.status];
  return (
    <div className="page">
      <header className="page-head">
        <div>
          <p className="small">
            <Link to="/activity">My activity</Link> / Audit record
          </p>
          <h1>{audit.title ?? "Question deleted"}</h1>
          <p className="mono">
            <span>{patientById(audit.patient_id)?.name}</span> <span>{localDateTime(audit.created_at)}</span>
          </p>
        </div>
        <div className="actions">
          <Link to={`/patients/${audit.patient_id}`} className="btn">
            Open chart
          </Link>
          <button type="button" className="btn" onClick={() => download.mutate()} disabled={download.isPending}>
            Download record
          </button>
          <button type="button" className="btn btn-primary" onClick={() => query.refetch()} disabled={query.isFetching}>
            {query.isFetching ? "Verifying…" : "Verify again"}
          </button>
        </div>
      </header>
      {download.isError || query.isRefetchError ? <p role="alert">The audit service can’t be reached. Try again.</p> : null}
      <dl className="card status-bar">
        <div>
          <dt>Record</dt>
          <dd>
            <Status tone={tone}>{label}</Status>
          </dd>
        </div>
        <div>
          <dt>Safety checks</dt>
          <dd>
            <ChecksStatus total={results.length} passed={results.filter((r) => r === "PASS").length} warnings={results.filter((r) => r === "WARN").length} />
          </dd>
        </div>
        <div>
          <dt>Human review</dt>
          <dd>
            <Status tone="idle">Not reviewed by a person</Status>
          </dd>
        </div>
      </dl>
      {audit.altered ? <p className="card explain">This is a sample. We changed one number in this copy on purpose, after it was sealed, to show what verification catches.</p> : null}
      <div className="columns audit-columns">
        <section className="card">
          <header>
            <h2>What happened</h2>
            <p>{audit.steps.length} steps, in order</p>
          </header>
          <ol className="steps">
            {stages.map((row) => (
              <li key={row.stage}>
                <button type="button" aria-pressed={row === selected} onClick={() => setChosen(row.stage)}>
                  <span className="mono">{range(row.steps)}</span>
                  <span>
                    <strong>{row.title}</strong>
                    <span>{row.detail}</span>
                    <span className="mono">{[...new Set(row.steps.map((s) => s.event_type))].join(", ")}</span>
                    {row.steps.every((s) => s.intact) ? null : <Status tone="bad">Changed after sealing</Status>}
                  </span>
                  <span className="mono">{row.seconds.toFixed(1)} s</span>
                </button>
              </li>
            ))}
          </ol>
        </section>
        <div>
          <section className="card detail" aria-live="polite">
            <header>
              <h2>{selected.stage === "answer" ? (!audit.note ? "Model’s answer" : audit.kind === "handoff" ? "Handoff note" : "Chart summary") : selected.title}</h2>
              <p>
                {selected.steps.length === 1 ? "Step" : "Steps"} {range(selected.steps)}
              </p>
            </header>
            <StageDetail audit={audit} stage={selected.stage} steps={selected.steps} />
          </section>
          <section className="card">
            <header>
              <h2>Proof</h2>
              <p>Checked {localDateTime(audit.verification.verified_at)}</p>
            </header>
            <ul className="rows">
              {PROOF.map(([key, title, method]) => {
                const [checkTone, checkLabel] = CHECK_STATUS[audit.verification.checks[key] ?? "NOT_RUN"];
                return (
                  <li key={key}>
                    <div>
                      <h3>{title}</h3>
                      <p>{method}</p>
                    </div>
                    <Status tone={checkTone}>{checkLabel}</Status>
                  </li>
                );
              })}
            </ul>
            {audit.text_deleted ? <p className="small">The text was deleted on {localDate(audit.expires_at!)}, so there is nothing left to compare.</p> : null}
            <p className="small">Verified means the record hasn’t changed. It doesn’t mean the answer is right.</p>
          </section>
        </div>
      </div>
    </div>
  );
}
