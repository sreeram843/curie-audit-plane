import { useEffect, useState } from "react";
import { type Item, type Patient, type Series, clock, dayMonth, levelOf } from "./chart";
import { Status } from "./ui";

export type Cited = { ids: string[]; text: string } | null;
const TABS = ["Overview", "Vitals", "Labs", "Medications", "Notes"] as const;
type Tab = (typeof TABS)[number];

const WIDTH = 520;
const HEIGHT = 52;

/** A reading counts as cited when the finding quotes its value. */
const quotes = (text: string, shown: string) =>
  new RegExp(`(^|[^\\d.])${shown.replace(/[.]/g, "\\.")}(?![\\d]|\\.\\d)`).test(text);

function Trend({ series, cited }: { series: Series; cited: Cited }) {
  const all = series.readings.flatMap((r) => r.values);
  const low = Math.min(...all, series.low);
  const high = Math.max(...all, series.high);
  const x = (index: number) => 14 + (index * (WIDTH - 28)) / (series.readings.length - 1);
  const y = (value: number) => 5 + ((high - value) / (high - low)) * (HEIGHT - 10);
  const active = cited?.ids.includes(series.id);
  return (
    <svg className="trend" viewBox={`0 0 ${WIDTH} ${HEIGHT}`} preserveAspectRatio="none" role="img" aria-label={`${series.name}: ${series.readings.map((r) => `${r.shown} at ${clock(r.at)}`).join(", ")}`}>
      <rect className="usual" x="0" width={WIDTH} y={y(series.high)} height={y(series.low) - y(series.high)} />
      {series.readings[0].values.map((_, line) => (
        <polyline key={line} className={line ? "line line-second" : "line"} points={series.readings.map((r, i) => `${x(i)},${y(r.values[line])}`).join(" ")} />
      ))}
      {series.readings.map((r, i) => {
        const quoted = active && quotes(cited!.text, r.shown);
        const out = levelOf(series, r.values[0]);
        return (
          <g key={r.id}>
            {quoted ? <rect className="cited-band" x={x(i) - 13} width="26" y="0" height={HEIGHT} /> : null}
            {r.values.map((value, line) => (
              // A zero-length round stroke stays a circle when the chart is stretched.
              <path key={line} d={`M${x(i)} ${y(value)}h0`} strokeWidth={line ? 5 : quoted ? 10 : out ? 7 : 5} className={line ? "dot" : quoted ? "dot dot-cited" : out ? "dot dot-out" : "dot"} />
            ))}
            <title>{`${r.shown} ${series.unit}, ${dayMonth(r.at)} ${clock(r.at)}`}</title>
          </g>
        );
      })}
    </svg>
  );
}

function Vitals({ patient, cited }: { patient: Patient; cited: Cited }) {
  const times = patient.vitals[0].readings;
  return (
    <section className="card vitals">
      <header>
        <h2>Vitals</h2>
        <p>
          24 hours to {dayMonth(times[times.length - 1].at)}, {clock(times[times.length - 1].at)}. Shaded band is the usual range.
        </p>
      </header>
      {patient.vitals.map((series) => (
        <div key={series.id} className="vital" data-record={series.id} data-cited={cited?.ids.includes(series.id) || undefined}>
          <div>
            <h3>{series.name}</h3>
            <p className={series.level ? "value value-out" : "value"}>
              <strong>{series.latest.shown}</strong> {series.unit}
              {series.level ? <span className="level">{series.level}</span> : null}
            </p>
          </div>
          <Trend series={series} cited={cited} />
        </div>
      ))}
      <div className="axis" aria-hidden="true">
        {times.map((r) => (
          <span key={r.id}>{clock(r.at)}</span>
        ))}
      </div>
    </section>
  );
}

function Labs({ patient, cited }: { patient: Patient; cited: Cited }) {
  const latest = patient.labs.reduce((a, s) => (s.latest.at > a ? s.latest.at : a), patient.labs[0].latest.at);
  return (
    <section className="card">
      <header>
        <h2>Labs</h2>
        <p>
          {dayMonth(latest)}, {clock(latest)}
        </p>
      </header>
      <ul className="rows">
        {patient.labs.map((s) => (
          <li key={s.id} data-record={s.id} data-cited={cited?.ids.includes(s.id) || undefined}>
            <div>
              <h3>{s.name}</h3>
              <p>
                {s.low} to {s.high} {s.unit}
                {s.previous ? `, was ${s.previous.shown}` : ""}
              </p>
            </div>
            {s.level ? <Status tone="warn">{s.level}</Status> : null}
            <span className="mono">{s.latest.shown}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Medications({ items, cited }: { items: Item[]; cited: Cited }) {
  return (
    <section className="card">
      <header>
        <h2>Medications</h2>
        <p>{items.length} active</p>
      </header>
      <ul className="rows">
        {items.map((item) => (
          <li key={item.id} data-record={item.id} data-cited={cited?.ids.includes(item.id) || undefined}>
            <div>
              <h3>{item.name}</h3>
              <p>{item.detail}</p>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Notes({ patient, cited }: { patient: Patient; cited: Cited }) {
  return patient.notes.map((note) => (
    <section key={note.id} className="card" data-record={note.id} data-cited={cited?.ids.includes(note.id) || undefined}>
      <header>
        <h2>Latest note</h2>
        <p>
          {note.name}, {clock(note.at)}
        </p>
      </header>
      <p className="note-text">{note.detail}</p>
    </section>
  ));
}

export function ChartView({ patient, cited }: { patient: Patient; cited: Cited }) {
  const [tab, setTab] = useState<Tab>("Overview");
  useEffect(() => {
    if (!cited) return;
    setTab("Overview");
    requestAnimationFrame(() => {
      const target = document.querySelector('[data-cited="true"]');
      target?.scrollIntoView?.({ block: "nearest" });
    });
  }, [cited]);
  const show = (name: Tab) => tab === "Overview" || tab === name;
  return (
    <div className="chart">
      <header className="card patient" data-record={patient.stayId}>
        <div>
          <h1>{patient.name}</h1>
          <p className="mono">
            <span>{patient.age} y</span> <span>{patient.sex}</span> <span>{patient.mrn}</span>{" "}
            <span>
              Bed {patient.bed}, day {patient.day}
            </span>
          </p>
        </div>
        <dl>
          <div data-cited={cited?.ids.some((id) => patient.problems.some((p) => p.id === id)) || undefined}>
            <dt>Problems</dt>
            <dd>{patient.problems.map((p) => p.name).join(", ")}</dd>
          </div>
          <div data-cited={(patient.allergyId && cited?.ids.includes(patient.allergyId)) || undefined}>
            <dt>Allergy</dt>
            <dd>{patient.allergy ? <Status tone="warn">{patient.allergy}</Status> : "None recorded"}</dd>
          </div>
        </dl>
      </header>
      <div className="tabs" role="group" aria-label="Chart sections">
        {TABS.map((name) => (
          <button key={name} type="button" aria-pressed={tab === name} onClick={() => setTab(name)}>
            {name}
          </button>
        ))}
      </div>
      <div className={tab === "Overview" ? "columns" : "columns columns-single"}>
        <div>
          {show("Vitals") ? <Vitals patient={patient} cited={cited} /> : null}
          {show("Notes") ? <Notes patient={patient} cited={cited} /> : null}
        </div>
        <div>
          {show("Labs") ? <Labs patient={patient} cited={cited} /> : null}
          {show("Medications") ? <Medications items={patient.medications} cited={cited} /> : null}
        </div>
      </div>
    </div>
  );
}
