import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, type KeyboardEvent, useEffect, useRef, useState } from "react";
import { ApiError, type Finding, type Kind, type ModelChoice, type NotePart, type Output, api } from "./api";
import type { Cited } from "./ChartView";
import { type Patient, cited } from "./chart";
import { Icon, type IconName, Link, Status, localTime } from "./ui";

type Request = { kind: Kind; question?: string; label: string; model: string };
export type Asked = Request & { id: string };

const WORKFLOWS: { kind: Kind; icon: IconName; title: string; detail: string }[] = [
  { kind: "summary", icon: "doc", title: "Summarize chart", detail: "Overview, abnormal results, notes and medicines" },
  { kind: "vitals", icon: "pulse", title: "Review vitals trends", detail: "Readings that changed or left the usual range" },
  { kind: "handoff", icon: "note", title: "Draft handoff note", detail: "A note you can edit and copy" },
];
// What a reader should do about each rule that can warn without blocking the answer.
const WARNINGS: Record<string, string> = {
  "citation_known.v1": "A linked record doesn’t exist. Don’t rely on that point.",
  "citation_values.v1": "A number isn’t in the records it links to. Check it against the chart.",
  "trend_direction.v1": "A trend is described in the wrong direction. Check it against the chart.",
  "medication_known.v1": "It names a medicine that isn’t on this chart. Check the medication list.",
  "range_claim.v1": "A result inside its usual range is called abnormal. Check it against the chart.",
  "allergy_claim.v1": "It says there are no allergies, but the chart doesn’t say that.",
  "evidence_refs.v1": "A point doesn’t link to a record. Check it against the chart.",
  "uncertainty.v1": "The answer doesn’t say what limits it.",
};
const OPEN_STATES = new Set(["QUEUED", "RUNNING"]);

export function Evidence({ refs, text, patient, onCite }: { refs: string[]; text: string; patient: Patient; onCite?: (cited: Cited) => void }) {
  return (
    <ul className="evidence" aria-label="Sources">
      {[...new Set(refs)].map((id) => {
        const label = cited(patient, id);
        return (
          <li key={id}>
            {label && onCite ? (
              <button type="button" className="chip" onClick={() => onCite({ ids: [id], text })}>
                {label}
              </button>
            ) : (
              <span className={label ? "chip" : "chip chip-unknown"}>{label ?? "Record not on this chart"}</span>
            )}
          </li>
        );
      })}
    </ul>
  );
}

function Warnings({ rules }: { rules?: string[] }) {
  if (!rules?.length) return null;
  return (
    <div className="warning">
      <Status tone="warn">Safety {rules.length === 1 ? "warning" : "warnings"}</Status>
      {rules.map((rule) => (
        <p key={rule}>{WARNINGS[rule] ?? "A safety check flagged this answer. The audit record says why."}</p>
      ))}
    </div>
  );
}

/** A small model sometimes writes the same finding again. Show it once, and say so. */
function distinct(findings: Finding[]) {
  const groups = new Map<string, { finding: Finding; count: number }>();
  for (const finding of findings) {
    const key = JSON.stringify([finding.text.trim(), [...finding.evidence_refs].sort()]);
    const group = groups.get(key);
    if (group) group.count += 1;
    else groups.set(key, { finding, count: 1 });
  }
  return [...groups.values()];
}

export function Answer({ output, patient, onCite }: { output: Output; patient: Patient; onCite?: (cited: Cited) => void }) {
  return (
    <div className="answer">
      <p className="reading">{output.summary}</p>
      {distinct(output.findings).map(({ finding, count }, index) => (
        <div key={index} className="finding">
          <p>{finding.text}</p>
          <Evidence refs={finding.evidence_refs} text={finding.text} patient={patient} onCite={onCite} />
          {count > 1 ? <p className="small">The model wrote this {count} times.</p> : null}
        </div>
      ))}
      <Limits output={output} />
    </div>
  );
}

function Limits({ output }: { output: Output }) {
  return (
    <dl className="limits">
      <dt>What limits this answer</dt>
      <dd>{output.uncertainty}</dd>
      {output.missing_data.length ? (
        <>
          <dt>Missing data, according to the model</dt>
          <dd>{[...new Set(output.missing_data)].join("; ")}</dd>
        </>
      ) : null}
    </dl>
  );
}

export function NoteParts({ note, patient, onCite }: { note: NotePart[]; patient: Patient; onCite?: (cited: Cited) => void }) {
  return note.map((part) => (
    <div key={part.title} className="finding">
      <h4>{part.title}</h4>
      <p>{part.text}</p>
      <Evidence refs={part.evidence_refs} text={part.text} patient={patient} onCite={onCite} />
      <p className="small">{part.source === "model" ? "Written by the model" : "Filled from the chart"}</p>
      {part.title === "To do" && part.evidence_refs.length ? (
        <p className="small">Picked out of the notes automatically. Read the notes for any it missed.</p>
      ) : null}
    </div>
  ));
}

function HandoffNote({ note, patient, onCite }: { note: NotePart[]; patient: Patient; onCite: (cited: Cited) => void }) {
  const original = note.map((part) => `${part.title}\n${part.text}`).join("\n\n");
  const [draft, setDraft] = useState<string | null>(null);
  const [copied, setCopied] = useState<"yes" | "no" | null>(null);
  const copy = () =>
    navigator.clipboard.writeText(draft ?? original).then(
      () => setCopied("yes"),
      () => setCopied("no"),
    );
  return (
    <div className="handoff">
      <h3>Handoff note, draft</h3>
      {draft === null ? (
        <NoteParts note={note} patient={patient} onCite={onCite} />
      ) : (
        <label>
          Handoff note
          <textarea rows={14} value={draft} onChange={(event) => setDraft(event.target.value)} />
        </label>
      )}
      <div className="actions">
        <button type="button" className="btn btn-primary" onClick={copy}>
          {copied === "yes" ? "Copied" : "Copy note"}
        </button>
        <button type="button" className="btn" onClick={() => setDraft(draft === null ? original : null)}>
          {draft === null ? "Edit" : "Undo edits"}
        </button>
      </div>
      {copied === "no" ? <p role="alert">The browser blocked copying. Select the text and copy it.</p> : null}
      {draft !== null ? <p className="small">Your edits stay on this page. The audit record keeps the original.</p> : null}
    </div>
  );
}

function AuditStrip({ id, steps, note }: { id: string; steps?: number; note: string }) {
  return (
    <div className="audit-strip">
      <div>
        {steps ? (
          <>
            <span className="tape" aria-hidden="true">
              {Array.from({ length: steps }, (_, index) => (
                <i key={index} />
              ))}
            </span>
            <strong>{steps} steps recorded and sealed</strong>
          </>
        ) : (
          <strong>Recorded, not sealed</strong>
        )}
      </div>
      <Link to={`/audit/${id}`} className="btn">
        View audit
      </Link>
      <p className="small">{note}</p>
    </div>
  );
}

const ORDINALS = ["1st", "2nd", "3rd"];

function Exchange({ asked, patient, other, onRetry, onCite }: {
  asked: Asked;
  patient: Patient;
  /** Another model that can answer now. */
  other?: ModelChoice;
  onRetry: (request: Request) => void;
  onCite: (cited: Cited) => void;
}) {
  const client = useQueryClient();
  const turn = useQuery({
    queryKey: ["turn", asked.id],
    queryFn: () => api.turn(asked.id),
    refetchInterval: (query) => (!query.state.data || OPEN_STATES.has(query.state.data.state) ? 2000 : false),
  });
  const stop = useMutation({ mutationFn: () => api.stop(asked.id), onSettled: () => turn.refetch() });
  const state = turn.data?.state;
  const finished = state !== undefined && !OPEN_STATES.has(state);
  useEffect(() => {
    if (finished) void client.invalidateQueries({ queryKey: ["turns"] });
  }, [finished, client]);

  const data = turn.data;
  return (
    <article className="exchange">
      <p className="question">{asked.label}</p>
      <div aria-live="polite">
        {!data ? (
          <p className="small">{turn.isError ? "Can’t reach the audit service. Still trying." : "Sending…"}</p>
        ) : state === "QUEUED" ? (
          <>
            <p>
              You are {ORDINALS[(data.position ?? 1) - 1] ?? `${data.position}th`} in line. The model answers one question at a time.
            </p>
            <button type="button" className="btn" onClick={() => stop.mutate()} disabled={stop.isPending}>
              Stop
            </button>
          </>
        ) : state === "RUNNING" ? (
          <ul className="progress">
            <li>
              Read the chart <Status tone="ok">Done</Status>
            </li>
            <li>
              Waiting for the model <Status tone="idle">Running</Status>
            </li>
            <li>
              Safety checks <Status tone="idle">Next</Status>
            </li>
            <li>
              Seal the record <Status tone="idle">Next</Status>
            </li>
          </ul>
        ) : state === "CANCELLED" ? (
          <p>Stopped. Nothing was sent to the model.</p>
        ) : state === "BLOCKED" ? (
          <>
            <Status tone="bad">Answer blocked</Status>
            <p>A safety check stopped this answer, so it isn’t shown. This demo describes what the chart says. It doesn’t recommend treatment.</p>
            <AuditStrip id={data.id} steps={data.step_count} note="The record shows which safety check stopped it." />
          </>
        ) : state === "FAILED" ? (
          <>
            <Status tone="warn">No answer</Status>
            <p>{data.model ?? "The model"} stopped before it finished. Ask again in a moment{other ? ", or use the other model" : ""}.</p>
            {other ? (
              <>
                <button type="button" className="btn btn-primary" onClick={() => onRetry({ kind: asked.kind, question: asked.question, label: asked.label, model: other.id })}>
                  Ask {other.name} instead
                </button>
                <Outside model={other} />
              </>
            ) : null}
            <AuditStrip id={data.id} note="The record shows how far it got." />
          </>
        ) : data.output ? (
          <>
            <Warnings rules={data.warnings} />
            {data.note && data.kind === "handoff" ? (
              <HandoffNote note={data.note} patient={patient} onCite={onCite} />
            ) : data.note ? (
              <div className="handoff">
                <h3>Chart summary</h3>
                <NoteParts note={data.note} patient={patient} onCite={onCite} />
              </div>
            ) : (
              <Answer output={data.output} patient={patient} onCite={onCite} />
            )}
            <AuditStrip id={data.id} steps={data.step_count} note={`AI-generated${data.model ? ` by ${data.model}` : ""}. Not reviewed by a person.`} />
          </>
        ) : (
          <p>This text was deleted after 7 days.</p>
        )}
      </div>
    </article>
  );
}

function Outside({ model }: { model: ModelChoice }) {
  return model.outside_service ? <p className="small">{model.outside_service} is an outside AI service that may keep your question.</p> : null;
}

function ModelSwitch({ models, current, onChoose }: { models: ModelChoice[]; current: ModelChoice; onChoose: (id: string) => void }) {
  return (
    <fieldset className="model-switch">
      <legend>Answered by</legend>
      <div>
        {models.map((model) => (
          <label key={model.id}>
            <input type="radio" name="chat-model" checked={model.id === current.id} onChange={() => onChoose(model.id)} />
            <span>
              {model.name}
              {model.available ? null : <small>Unavailable</small>}
            </span>
          </label>
        ))}
      </div>
    </fieldset>
  );
}

export function ChatPanel({ patient, asked, chosen, onChoose, onAsked, onCite, onClose }: {
  patient: Patient;
  asked: Asked[];
  chosen: string | null;
  onChoose: (model: string) => void;
  onAsked: (asked: Asked) => void;
  onCite: (cited: Cited) => void;
  onClose: () => void;
}) {
  const [text, setText] = useState("");
  const panel = useRef<HTMLElement>(null);
  const messages = useRef<HTMLDivElement>(null);
  // The free tunnel allows 20,000 requests a month, so an open tab must not use many.
  const status = useQuery({ queryKey: ["status"], queryFn: api.status, refetchInterval: 300_000 });
  const ask = useMutation({
    mutationFn: ({ kind, question, model }: Request) =>
      api.ask({ patient_id: patient.id, kind, ...(question ? { question } : {}), model }),
    onSuccess: ({ id }, request) => {
      if (request.question) setText("");
      onAsked({ id, ...request });
    },
    onSettled: () => status.refetch(),
  });
  const models = status.data?.models ?? [];
  const current = models.find((model) => model.id === chosen) ?? models[0];
  const other = models.find((model) => model.id !== current?.id && model.available);
  const down = status.isError || current?.available === false;
  const limited = !down && status.data?.remaining === 0;
  useEffect(() => panel.current?.focus(), []);
  useEffect(() => {
    const box = messages.current;
    if (box) box.scrollTop = box.scrollHeight;
  }, [asked.length, down, limited]);

  const error = ask.error instanceof ApiError ? ask.error : null;
  const ready = Boolean(current) && !down && !limited && !ask.isPending;

  const submit = (event?: FormEvent) => {
    event?.preventDefault();
    const question = text.trim();
    if (ready && question) ask.mutate({ kind: "question", question, label: question, model: current!.id });
  };
  const run = (kind: Kind, label: string) => ask.mutate({ kind, label, model: current!.id });
  const choose = (model: string) => {
    if (error) ask.reset();
    onChoose(model);
  };
  const keys = (event: KeyboardEvent) => {
    if (event.key === "Escape") onClose();
  };

  return (
    <aside className="chat" role="dialog" aria-label={`Ask about ${patient.name}`} tabIndex={-1} ref={panel} onKeyDown={keys}>
      <header>
        <Icon name="chat" />
        <h2>Ask about {patient.name}</h2>
        <button type="button" className="icon-button" aria-label="Close chat" onClick={onClose}>
          <Icon name="close" />
        </button>
      </header>
      {current && models.length > 1 ? <ModelSwitch models={models} current={current} onChoose={choose} /> : null}
      <div className="messages" ref={messages}>
        {asked.length === 0 && !down && !limited ? (
          <>
            <div className="intro">
              <h3>What would you like to know?</h3>
              <p>The model gets only this chart. It can still be wrong, so check the linked records.</p>
            </div>
            <div className="workflows">
              <h4>Run a workflow</h4>
              {WORKFLOWS.map((item) => (
                <button key={item.kind} type="button" className="workflow" disabled={!ready} onClick={() => run(item.kind, item.title)}>
                  <Icon name={item.icon} />
                  <span>
                    <strong>{item.title}</strong>
                    <small>{item.detail}</small>
                  </span>
                </button>
              ))}
            </div>
          </>
        ) : null}
        {asked.map((item) => (
          <Exchange
            key={item.id}
            asked={item}
            patient={patient}
            other={limited || ask.isPending ? undefined : models.find((model) => model.id !== item.model && model.available)}
            onRetry={(request) => {
              choose(request.model);
              ask.mutate(request);
            }}
            onCite={onCite}
          />
        ))}
        {down ? (
          <div className="notice" role="status">
            <Status tone="warn">
              {status.isError ? "AI chat is unavailable" : other || models.length === 1 ? `${current!.name} isn’t available` : "No AI model is available"}
            </Status>
            <p>
              {status.isError
                ? "The audit service can’t be reached. The chart still works."
                : other
                  ? `It may be off or disconnected. You can switch to ${other.name}, or try again later.`
                  : "It may be off or disconnected. The chart still works. Try again later."}
            </p>
            <div className="actions">
              {other && !status.isError ? (
                <button type="button" className="btn btn-primary" onClick={() => choose(other.id)}>
                  Use {other.name}
                </button>
              ) : null}
              <button type="button" className="btn" onClick={() => status.refetch()} disabled={status.isFetching}>
                Try again
              </button>
            </div>
            {other && !status.isError ? <Outside model={other} /> : null}
          </div>
        ) : null}
        {limited ? (
          <div className="notice" role="status">
            <Status tone="warn">Limit reached</Status>
            <p>
              You’ve asked {status.data!.limit} questions this hour.
              {status.data!.retry_at ? ` You can ask again at ${localTime(status.data!.retry_at)}.` : ""}
            </p>
            <Link to="/activity" className="btn">
              Open My activity
            </Link>
          </div>
        ) : null}
        {asked.length > 0 && !down && !limited ? (
          <div className="workflow-row" role="group" aria-label="Run a workflow">
            {WORKFLOWS.map((item) => (
              <button key={item.kind} type="button" className="chip" disabled={!ready} onClick={() => run(item.kind, item.title)}>
                {item.title}
              </button>
            ))}
          </div>
        ) : null}
      </div>
      <form className="composer" onSubmit={submit}>
        {error ? (
          <div role="alert" className="composer-error">
            <Status tone="bad">Not sent</Status>
            <p>{error.message}</p>
          </div>
        ) : null}
        <div className={error?.code === "personal_details" ? "message message-bad" : "message"}>
          <textarea
            aria-label="Your question"
            rows={1}
            maxLength={500}
            value={text}
            disabled={down || limited || !current}
            placeholder={down ? "Can’t send right now" : limited ? "Limit reached" : "Ask a question about this chart"}
            onChange={(event) => {
              setText(event.target.value);
              if (error) ask.reset();
            }}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault();
                submit();
              }
            }}
          />
          <button type="submit" aria-label="Send" disabled={!ready || !text.trim()}>
            <Icon name="send" />
          </button>
        </div>
        <p className="small">
          {current?.outside_service
            ? `Questions go to ${current.outside_service}, an outside AI service that may keep them. `
            : ""}
          Demo only. Don’t enter real patient details.
        </p>
      </form>
    </aside>
  );
}
