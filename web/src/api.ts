export type Finding = { text: string; evidence_refs: string[] };
// Code fills "chart" parts before the model runs; the model writes only the "model" part.
export type NotePart = Finding & { title: string; source: "model" | "chart" };
export type Output = { summary: string; findings: Finding[]; uncertainty: string; missing_data: string[] };
export type Kind = "question" | "summary" | "vitals" | "handoff";
export type Check = "VERIFIED" | "INCOMPLETE" | "FAILED" | "NOT_RUN" | "TAMPERED";

export type TurnSummary = {
  id: string;
  model?: string | null; // the name a visitor chose; missing on older records
  patient_id: string;
  kind: Kind | "medications"; // the medication check was removed; old records remain
  title: string | null;
  state: "QUEUED" | "RUNNING" | "DONE" | "BLOCKED" | "FAILED" | "CANCELLED";
  created_at: string;
  expires_at: string | null;
  text_deleted: boolean;
  sample: boolean;
  altered: boolean;
};
export type Turn = TurnSummary & { output: Output | null; note: NotePart[] | null; position?: number; step_count?: number; warnings?: string[] };
export type ListedTurn = TurnSummary & {
  verification_status: Check;
  checks: { total: number; passed: number; warnings: number } | null;
};
/** The provider's own description. Every part can be missing. */
export type ModelDetails = {
  name?: string;
  publisher?: string;
  architecture?: string;
  parameters?: string;
  format?: string;
  quantization?: string;
  size_bytes?: number;
  context_window?: number;
  loaded_context?: number;
  max_output_tokens?: number;
  not_provided?: string[];
  /** Taken by Curie from the model files, not a claim by the provider. */
  weights?: { out_of_date?: boolean; measured_at: string; files_sha256?: string; weights?: { name: string; sha256: string }[] };
};
export type Step = {
  sequence: number;
  event_type: string;
  occurred_at: string;
  digest: string | null;
  intact: boolean;
  details: {
    model_id?: string;
    requested_model?: string;
    provider_id?: string;
    decoding_params?: { temperature?: number; thinking?: string; max_tokens?: number };
    model_details?: ModelDetails;
    reply?: { system_fingerprint?: string; finish_reason?: string };
    token_usage?: { prompt_tokens?: number; completion_tokens?: number; cached_tokens?: number; reasoning_tokens?: number };
    prompt_version?: string;
    requested_at?: string;
    responded_at?: string;
    rule_id?: string;
    result?: "PASS" | "WARN" | "BLOCK" | "ERROR";
    message?: string;
    item_count?: number;
    finding_count?: number;
  };
};
export type Audit = TurnSummary & {
  status: string;
  question: string | null;
  sources: { id: string; label: string }[];
  facts: string[];
  output: Output | null;
  note: NotePart[] | null;
  withheld: boolean;
  steps: Step[];
  verification: { status: Check; verified_at: string; reason: string; checks: Record<string, Check> };
};
export type ModelChoice = { id: string; name: string; outside_service: string | null; available: boolean };
export type ServiceStatus = { limit: number; remaining: number; retry_at: string | null; models: ModelChoice[] };

export class ApiError extends Error {
  constructor(
    readonly code: string,
    message: string,
    readonly retryAt?: string,
  ) {
    super(message);
  }
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api${path}`, init);
  } catch {
    throw new ApiError("unreachable", "The audit service can’t be reached.");
  }
  if (response.status === 204) return undefined as T;
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = body?.detail;
    // A validation error is a list; its text is for developers, not for this page.
    throw detail?.code
      ? new ApiError(detail.code, detail.message, detail.retry_at)
      : new ApiError(response.status >= 500 ? "unreachable" : "refused", "That didn’t work. Try again.");
  }
  return body as T;
}

export const api = {
  status: () => call<ServiceStatus>("/status"),
  ask: (body: { patient_id: string; kind: Kind; question?: string; model: string }) =>
    call<{ id: string }>("/turns", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  turn: (id: string) => call<Turn>(`/turns/${encodeURIComponent(id)}`),
  stop: (id: string) => call<void>(`/turns/${encodeURIComponent(id)}`, { method: "DELETE" }),
  turns: () => call<{ turns: ListedTurn[]; samples: ListedTurn[] }>("/turns"),
  audit: (id: string) => call<Audit>(`/turns/${encodeURIComponent(id)}/audit`),
  record: (id: string) => call<object>(`/turns/${encodeURIComponent(id)}/record`),
};
