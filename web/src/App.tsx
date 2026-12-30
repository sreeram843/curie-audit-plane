import { useEffect, useRef, useState } from "react";
import { ActivityView } from "./ActivityView";
import { AuditView } from "./AuditView";
import { patientById, patients } from "./chart";
import { type Cited, ChartView } from "./ChartView";
import { type Asked, ChatPanel } from "./ChatPanel";
import { Icon, Link, usePath } from "./ui";

// Storage can be missing or blocked by the browser; a choice then lasts for the visit.
function saved(key: string, next?: string): string | null {
  try {
    if (next) window.localStorage.setItem(key, next);
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function useTheme() {
  const [dark, setDark] = useState(() => {
    const theme = saved("theme");
    return theme ? theme === "dark" : (window.matchMedia?.("(prefers-color-scheme: dark)").matches ?? false);
  });
  useEffect(() => {
    document.documentElement.dataset.theme = dark ? "dark" : "light";
  }, [dark]);
  const toggle = () => {
    saved("theme", dark ? "light" : "dark");
    setDark(!dark);
  };
  return [dark, toggle] as const;
}

export function App() {
  const path = usePath();
  const [dark, toggleTheme] = useTheme();
  const [menu, setMenu] = useState(false);
  const [open, setOpen] = useState(false);
  const [asked, setAsked] = useState<Record<string, Asked[]>>({});
  const [model, setModel] = useState(() => saved("chat-model"));
  const [cited, setCited] = useState<Cited>(null);
  const launcher = useRef<HTMLButtonElement>(null);
  const [, section, id] = path.split("/");
  const onChart = section === "" || section === "patients";
  const patient = onChart ? (id ? patientById(id) : patients[0]) : undefined;

  useEffect(() => {
    setMenu(false);
    setCited(null);
  }, [path]);
  useEffect(() => {
    document.title = patient ? `${patient.name} · Curie` : section === "audit" ? "Audit record · Curie" : "My activity · Curie";
  }, [patient, section]);

  const close = () => {
    setOpen(false);
    setCited(null);
    requestAnimationFrame(() => launcher.current?.focus());
  };

  return (
    <div className={open && patient ? "app app-chat" : "app"}>
      <nav className={menu ? "nav nav-open" : "nav"} aria-label="Main">
        <Link to="/" className="brand">
          <span className="mark" aria-hidden="true">
            <i />
            <i />
            <i />
          </span>
          Curie
        </Link>
        <h2>Patients</h2>
        {patients.map((row) => (
          <Link key={row.id} to={`/patients/${row.id}`} current={patient?.id === row.id}>
            <Icon name="person" />
            {row.name}
            <span className="mono">{row.bed}</span>
          </Link>
        ))}
        <h2>This browser</h2>
        <Link to="/activity" current={!onChart}>
          <Icon name="history" />
          My activity
        </Link>
        <p className="small">No login. Other visitors can’t see what you ask, but whoever runs this demo can. Chat text is deleted here after 7 days.</p>
      </nav>
      <div className="body">
        <header className="topbar">
          <button type="button" className="icon-button menu-button" aria-label="Menu" aria-expanded={menu} onClick={() => setMenu(!menu)}>
            <Icon name="menu" />
          </button>
          <strong className="tag">Made-up patients only</strong>
          <button type="button" className="icon-button" aria-label={dark ? "Use light theme" : "Use dark theme"} onClick={toggleTheme}>
            <Icon name="theme" />
          </button>
        </header>
        <main>
          {patient ? (
            <ChartView key={patient.id} patient={patient} cited={cited} />
          ) : section === "activity" ? (
            <ActivityView />
          ) : section === "audit" && id ? (
            <AuditView key={id} id={id} />
          ) : (
            <div className="page">
              <h1>Page not found</h1>
              <p>
                <Link to="/">Open a patient chart</Link>
              </p>
            </div>
          )}
        </main>
      </div>
      {patient && open ? (
        <ChatPanel
          key={patient.id}
          patient={patient}
          asked={asked[patient.id] ?? []}
          chosen={model}
          onChoose={(next) => {
            saved("chat-model", next);
            setModel(next);
          }}
          onAsked={(item) => setAsked((all) => ({ ...all, [patient.id]: [...(all[patient.id] ?? []), item] }))}
          onCite={(next) => {
            setCited(next);
            // On a phone the panel covers the chart, so step aside to show the record.
            if (window.matchMedia?.("(max-width: 900px)").matches) setOpen(false);
          }}
          onClose={close}
        />
      ) : null}
      {patient && !open ? (
        <button type="button" className="launcher" ref={launcher} onClick={() => setOpen(true)}>
          <Icon name="chat" />
          Ask AI
        </button>
      ) : null}
    </div>
  );
}
