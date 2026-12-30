import { useQuery } from "@tanstack/react-query";
import { type ListedTurn, api } from "./api";
import { CHECK_STATUS, ChecksStatus } from "./AuditView";
import { patientById } from "./chart";
import { Link, Status, localDateTime, plural } from "./ui";

function Table({ title, note, rows }: { title: string; note: string; rows: ListedTurn[] }) {
  return (
    <section className="card">
      <header>
        <h2>{title}</h2>
        <p>{note}</p>
      </header>
      <table>
        <thead>
          <tr>
            {["Question or workflow", "Patient", "Asked", "Safety checks", "Record"].map((name) => (
              <th key={name} scope="col">
                {name}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const [tone, label] = CHECK_STATUS[row.verification_status];
            return (
              <tr key={row.id}>
                <td>
                  <Link to={`/audit/${row.id}`}>{row.title ?? "Question deleted"}</Link>
                  {row.altered ? <small>Changed on purpose after sealing</small> : null}
                </td>
                <td data-label="Patient">{patientById(row.patient_id)?.name}</td>
                <td data-label="Asked" className="mono">
                  {localDateTime(row.created_at)}
                </td>
                <td data-label="Safety checks">{row.checks ? <ChecksStatus {...row.checks} /> : <Status tone="idle">Not run</Status>}</td>
                <td data-label="Record">
                  <Status tone={tone}>{label}</Status>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </section>
  );
}

export function ActivityView() {
  const query = useQuery({ queryKey: ["turns"], queryFn: api.turns });
  return (
    <div className="page">
      <h1>My activity</h1>
      <p>Everything you asked in this browser. Clearing your browser data removes your access to it.</p>
      {query.isError ? (
        <>
          <p role="alert">The audit service can’t be reached. Your records come back when it does.</p>
          <button type="button" className="btn" onClick={() => query.refetch()}>
            Try again
          </button>
        </>
      ) : null}
      {query.data ? (
        <>
          {query.data.turns.length ? (
            <Table title="Yours" note={plural(query.data.turns.length, "record")} rows={query.data.turns} />
          ) : (
            <section className="card">
              <h2>Nothing asked yet</h2>
              <p>
                <Link to="/">Open a patient chart</Link> and choose Ask AI.
              </p>
            </section>
          )}
          {query.data.samples.length ? <Table title="Samples" note="Visible to everyone" rows={query.data.samples} /> : null}
        </>
      ) : null}
    </div>
  );
}
