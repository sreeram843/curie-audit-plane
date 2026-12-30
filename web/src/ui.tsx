import { type MouseEvent, type ReactNode, useEffect, useState } from "react";

const PATHS = {
  chat: "M21 12a8 8 0 0 1-11.6 7.1L4 21l1.9-5.2A8 8 0 1 1 21 12ZM9 11h7M9 14.5h4",
  pulse: "M3 12h4l2.5-7 5 14 2.5-7h4",
  doc: "M6 3h8l5 5v13H6zM14 3v5h5M9 13h7M9 17h5",
  pill: "m10.5 20.5 10-10a4.95 4.95 0 0 0-7-7l-10 10a4.95 4.95 0 0 0 7 7ZM8.5 8.5l7 7",
  note: "M12 20h9M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z",
  send: "M12 19V5M5 12l7-7 7 7",
  close: "M18 6 6 18M6 6l12 12",
  person: "M16 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM4 21a8 8 0 0 1 16 0",
  menu: "M4 7h16M4 12h16M4 17h16",
  history: "M3 12a9 9 0 1 0 3-6.7L3 8M3 3v5h5M12 7v5l3 2",
  theme: "M21 12.8A9 9 0 1 1 11.2 3 7 7 0 0 0 21 12.8Z",
  ok: "m5 12 5 5 9-10",
  warn: "M12 5v9M12 18.5v.5",
  bad: "M17 7 7 17M7 7l10 10",
  idle: "M6 12h12",
};
export type IconName = keyof typeof PATHS;

export function Icon({ name, size = 20 }: { name: IconName; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={PATHS[name]} />
    </svg>
  );
}

export type Tone = "ok" | "warn" | "bad" | "idle";

export function Status({ tone, children }: { tone: Tone; children: ReactNode }) {
  return (
    <span className={`status status-${tone}`}>
      <Icon name={tone} size={12} />
      <span>{children}</span>
    </span>
  );
}

const NAVIGATE = "curie:navigate";

export function navigate(path: string) {
  window.history.pushState(null, "", path);
  window.dispatchEvent(new Event(NAVIGATE));
  window.scrollTo?.(0, 0);
}

export function usePath() {
  const [path, setPath] = useState(window.location.pathname);
  useEffect(() => {
    const update = () => setPath(window.location.pathname);
    window.addEventListener("popstate", update);
    window.addEventListener(NAVIGATE, update);
    return () => {
      window.removeEventListener("popstate", update);
      window.removeEventListener(NAVIGATE, update);
    };
  }, []);
  return path;
}

export function Link({ to, className, current, children }: { to: string; className?: string; current?: boolean; children: ReactNode }) {
  const go = (event: MouseEvent) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
    event.preventDefault();
    navigate(to);
  };
  return (
    <a href={to} className={className} onClick={go} aria-current={current ? "page" : undefined}>
      {children}
    </a>
  );
}

const local = (options: Intl.DateTimeFormatOptions) => (iso: string) =>
  new Intl.DateTimeFormat("en-GB", options).format(new Date(iso));
export const localTime = local({ hour: "2-digit", minute: "2-digit" });
export const localDateTime = local({ day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
export const localDate = local({ day: "numeric", month: "short", year: "numeric" });

export const plural = (count: number, word: string) => `${count} ${word}${count === 1 ? "" : "s"}`;
