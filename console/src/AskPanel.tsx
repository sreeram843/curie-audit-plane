import { useMutation, useQuery } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { api } from "./api";

type Encounter = {
  encounter_id: string;
  label: string;
  counts: { Condition: number; MedicationRequest: number; Observation: number };
};

export type Source = { id: string; type: string; label: string };

type Asked = { transaction: { transaction_id: string } };

export function AskPanel({ onAsked }: { onAsked: (transactionId: string) => void }) {
  const [encounterId, setEncounterId] = useState("");
  const [question, setQuestion] = useState("");
  const encounters = useQuery({
    queryKey: ["encounters"],
    staleTime: Infinity,
    retry: false,
    queryFn: () => api<{ enabled: boolean; encounters: Encounter[] }>("/encounters"),
  });
  const ask = useMutation({
    mutationFn: () =>
      api<Asked>("/transactions/ask", {
        method: "POST",
        body: JSON.stringify({ encounter_id: encounterId, question }),
      }),
    onSuccess: (data) => onAsked(data.transaction.transaction_id),
  });

  if (encounters.isError) return <p className="ask-note" role="alert">Encounters could not be loaded.</p>;
  if (!encounters.data?.enabled) return null;

  const submit = (event: FormEvent) => {
    event.preventDefault();
    ask.mutate();
  };

  return (
    <form className="ask" onSubmit={submit} aria-label="Ask about an encounter">
      <label>
        Encounter
        <select value={encounterId} onChange={(event) => setEncounterId(event.target.value)} required>
          <option value="">Choose an encounter</option>
          {encounters.data.encounters.map((row) => (
            <option key={row.encounter_id} value={row.encounter_id}>
              {row.label} · {row.counts.Condition} diagnoses · {row.counts.Observation} labs · {row.encounter_id.slice(0, 8)}
            </option>
          ))}
        </select>
      </label>
      <label>
        Question
        <textarea
          value={question}
          maxLength={500}
          rows={3}
          onChange={(event) => setQuestion(event.target.value)}
          required
        />
      </label>
      <button type="submit" className="btn-run" disabled={ask.isPending || !encounterId || !question.trim()}>
        {ask.isPending ? "Waiting for the model…" : "Ask"}
      </button>
      {ask.isError ? <p className="ask-note" role="alert">{ask.error.message}</p> : null}
      <p className="ask-note">MIMIC-IV demo: de-identified records, open license. Research use only.</p>
    </form>
  );
}

export function QuestionAnswer({
  question,
  output,
  sources,
}: {
  question: string;
  output: { summary: string; findings: { text: string; evidence_refs: string[] }[] };
  sources: Source[];
}) {
  const byId = new Map(sources.map((source) => [source.id, source]));
  return (
    <section className="qa" aria-label="Question and answer">
      <h3>{question}</h3>
      <p className="qa-answer">{output.summary}</p>
      <ul className="qa-findings">
        {output.findings.map((finding, index) => (
          <li key={index}>
            <p>{finding.text}</p>
            <ul aria-label="Cited records">
              {finding.evidence_refs.map((ref) => (
                <li key={ref} data-known={byId.has(ref)}>
                  <code>{ref}</code> {byId.get(ref)?.label ?? "Not in the records given to the model"}
                </li>
              ))}
              {finding.evidence_refs.length === 0 ? <li data-known="false">No record cited</li> : null}
            </ul>
          </li>
        ))}
      </ul>
      <details>
        <summary>All {sources.length} records given to the model</summary>
        <table>
          <thead>
            <tr>
              <th scope="col">ID</th>
              <th scope="col">Type</th>
              <th scope="col">Record</th>
            </tr>
          </thead>
          <tbody>
            {sources.map((source) => (
              <tr key={source.id}>
                <td><code>{source.id}</code></td>
                <td>{source.type}</td>
                <td>{source.label}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </section>
  );
}
