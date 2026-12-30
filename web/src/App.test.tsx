import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";

type Reply = { status?: number; body?: unknown };
let routes: Record<string, Reply | (() => Reply)>;
let sent: { method: string; url: string; body?: string }[];

const turn = (over: object = {}) => ({
  id: "t1",
  patient_id: "elena-marsh",
  kind: "question",
  title: "Is she getting worse?",
  state: "DONE",
  created_at: "2026-12-29T08:14:02+00:00",
  expires_at: "2027-01-05T08:14:02+00:00",
  text_deleted: false,
  sample: false,
  altered: false,
  step_count: 15,
  output: {
    summary: "Yes, over the last day.",
    findings: [{ text: "Heart rate rose from 88 /min to 110 /min.", evidence_refs: ["em-hr", "made-up"] }],
    uncertainty: "Short time frame.",
    missing_data: ["Urine output"],
  },
  ...over,
});

const LOCAL = { id: "local", name: "Local Mac mini", outside_service: null, available: true };
const DEEPSEEK = { id: "hosted", name: "DeepSeek", outside_service: "DeepSeek", available: true };
const serviceStatus = (models: object[], over = {}) => ({ limit: 20, remaining: 20, retry_at: null, models, ...over });

const step = (sequence: number, event_type: string, details = {}, intact = true) => ({
  sequence,
  event_type,
  occurred_at: `2026-12-29T08:14:${String(sequence).padStart(2, "0")}+00:00`,
  digest: "a".repeat(64),
  intact,
  details,
});

const audit = (over: object = {}) => ({
  ...turn(),
  status: "COMPLETED",
  human_review: "NOT_REQUIRED",
  question: "Is she getting worse?",
  sources: [{ id: "em-hr", label: "Heart rate rose from 88 /min to 110 /min." }],
  facts: [],
  note: null,
  withheld: false,
  steps: [
    step(0, "transaction.started"),
    step(1, "input.manifest.created", { item_count: 51 }),
    step(2, "transformation.applied", { operation_name: "summarize_trends" }),
    step(3, "context.manifest.created"),
    step(4, "model.requested", { model_id: "medgemma", prompt_version: "chart-question.v1", requested_at: "2026-12-29T08:14:03+00:00", responded_at: "2026-12-29T08:14:12+00:00" }),
    step(5, "model.responded"),
    step(6, "structured_output.validated", { finding_count: 1 }),
    step(7, "guardrail.completed", { rule_id: "citation_known.v1", result: "PASS", message: "every citation matches" }),
    step(8, "guardrail.completed", { rule_id: "trend_direction.v1", result: "WARN", message: "1 trends are described in the opposite direction to the chart" }),
    step(9, "transaction.completed"),
    step(10, "integrity.proof_committed"),
  ],
  verification: {
    status: "VERIFIED",
    verified_at: "2026-12-29T08:15:20+00:00",
    reason: "",
    checks: { chain: "VERIFIED", merkle: "VERIFIED", signature: "VERIFIED", content_refs: "VERIFIED", required_events: "VERIFIED" },
  },
  ...over,
});

beforeEach(() => {
  sent = [];
  routes = {
    "GET /api/status": { body: serviceStatus([LOCAL]) },
    "POST /api/turns": { status: 202, body: { id: "t1" } },
    "GET /api/turns/t1": { body: turn() },
    "GET /api/turns/t1/audit": { body: audit() },
    "GET /api/turns": { body: { turns: [], samples: [] } },
  };
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    const method = init.method ?? "GET";
    sent.push({ method, url, body: init.body as string });
    const route = routes[`${method} ${url}`];
    const reply = typeof route === "function" ? route() : route;
    if (!reply) throw new TypeError("network down");
    const status = reply.status ?? 200;
    return new Response(status === 204 ? null : JSON.stringify(reply.body), { status });
  });
});

beforeEach(() => {
  const kept = new Map<string, string>();
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => kept.get(key) ?? null,
    setItem: (key: string, value: string) => void kept.set(key, value),
  });
});
beforeEach(() => void vi.spyOn(window, "scrollTo").mockImplementation(() => {}));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function open(path = "/") {
  window.history.replaceState(null, "", path);
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <App />
    </QueryClientProvider>,
  );
}

async function openChat() {
  open();
  fireEvent.click(await screen.findByRole("button", { name: "Ask AI" }));
  const panel = await screen.findByRole("dialog", { name: "Ask about Elena Marsh" });
  return within(panel);
}

async function send(panel: ReturnType<typeof within>, text = "Is she getting worse?") {
  await waitFor(() => expect(panel.getByLabelText("Your question")).toBeEnabled());
  fireEvent.change(panel.getByLabelText("Your question"), { target: { value: text } });
  fireEvent.click(panel.getByRole("button", { name: "Send" }));
}

describe("chart", () => {
  it("shows the patient, vitals, labs and medications", async () => {
    open();
    expect(await screen.findByRole("heading", { level: 1, name: "Elena Marsh" })).toBeVisible();
    for (const name of ["Vitals", "Labs", "Medications"]) {
      expect(screen.getByRole("heading", { level: 2, name })).toBeVisible();
    }
    expect(screen.getByText("Made-up patients only")).toBeVisible();
  });

  it("still works when the chat service cannot be reached", async () => {
    delete routes["GET /api/status"];
    const panel = await openChat();
    expect(await panel.findByText("AI chat is unavailable")).toBeVisible();
    expect(panel.getByLabelText("Your question")).toBeDisabled();
    expect(screen.getByRole("heading", { level: 1, name: "Elena Marsh" })).toBeInTheDocument();
  });
});

describe("chat", () => {
  it("answers a question with evidence and a link to its audit record", async () => {
    const panel = await openChat();
    await send(panel);
    expect(await panel.findByText("Yes, over the last day.")).toBeVisible();
    expect(JSON.parse(sent.find((r) => r.method === "POST")!.body!)).toEqual({
      patient_id: "elena-marsh",
      kind: "question",
      question: "Is she getting worse?",
      model: "local",
    });
    expect(panel.getByText("AI-generated. Not reviewed by a person.")).toBeVisible();
    expect(panel.getByText("Record not on this chart")).toBeVisible();
    fireEvent.click(panel.getByRole("button", { name: "Heart rate, 7 readings" }));
    expect(document.querySelector('[data-record="em-hr"]')).toHaveAttribute("data-cited", "true");
    fireEvent.click(panel.getByRole("link", { name: "View audit" }));
    expect(await screen.findByRole("heading", { level: 1, name: "Is she getting worse?" })).toBeVisible();
  });

  it("runs a workflow without a typed question", async () => {
    const panel = await openChat();
    await waitFor(() => expect(panel.getByRole("button", { name: /Review vitals trends/ })).toBeEnabled());
    fireEvent.click(panel.getByRole("button", { name: /Review vitals trends/ }));
    await panel.findByText("Yes, over the last day.");
    expect(JSON.parse(sent.find((r) => r.method === "POST")!.body!)).toEqual({ patient_id: "elena-marsh", kind: "vitals", model: "local" });
    expect(screen.queryByRole("button", { name: /Check medications/ })).toBeNull();
  });

  it("keeps the typed text when personal details stop it", async () => {
    routes["POST /api/turns"] = {
      status: 422,
      body: { detail: { code: "personal_details", message: "This looks like it has a phone number. Remove it to send your question." } },
    };
    const panel = await openChat();
    await send(panel, "Compare with 555-0142");
    expect(await panel.findByText(/looks like it has a phone number/)).toBeVisible();
    expect(panel.getByLabelText("Your question")).toHaveValue("Compare with 555-0142");
  });

  it("says when a visitor can ask again", async () => {
    routes["GET /api/status"] = { body: serviceStatus([LOCAL], { remaining: 0, retry_at: "2026-12-29T09:14:00+00:00" }) };
    const panel = await openChat();
    expect(await panel.findByText("Limit reached")).toBeVisible();
    expect(panel.getByLabelText("Your question")).toBeDisabled();
  });

  it("withholds a blocked answer and still links to its record", async () => {
    routes["GET /api/turns/t1"] = { body: turn({ state: "BLOCKED", output: null }) };
    const panel = await openChat();
    await send(panel);
    expect(await panel.findByText("Answer blocked")).toBeVisible();
    expect(panel.getByRole("link", { name: "View audit" })).toBeVisible();
  });

  it("shows a safety warning next to the answer, not only in the audit record", async () => {
    routes["GET /api/turns/t1"] = { body: turn({ warnings: ["citation_values.v1"] }) };
    const panel = await openChat();
    await send(panel);
    expect(await panel.findByText("Safety warning")).toBeVisible();
    expect(panel.getByText(/A number isn’t in the records it links to/)).toBeVisible();
  });

  it("shows a repeated finding once and says it was repeated", async () => {
    const finding = turn().output!.findings[0];
    routes["GET /api/turns/t1"] = { body: turn({ output: { ...turn().output, findings: [finding, finding, finding] } }) };
    const panel = await openChat();
    await send(panel);
    expect(await panel.findAllByText(finding.text)).toHaveLength(1);
    expect(panel.getByText("The model wrote this 3 times.")).toBeVisible();
  });

  it("shows the place in line and lets the visitor leave it", async () => {
    routes["GET /api/turns/t1"] = { body: turn({ state: "QUEUED", position: 2, output: null }) };
    routes["DELETE /api/turns/t1"] = () => {
      routes["GET /api/turns/t1"] = { body: turn({ state: "CANCELLED", output: null }) };
      return { status: 204 };
    };
    const panel = await openChat();
    await send(panel);
    expect(await panel.findByText(/2nd in line/)).toBeVisible();
    fireEvent.click(panel.getByRole("button", { name: "Stop" }));
    expect(await panel.findByText("Stopped. Nothing was sent to the model.")).toBeVisible();
  });

  it("shows which parts of a handoff note the model wrote", async () => {
    const part = (title: string, text: string, source: string) => ({ title, text, source, evidence_refs: ["em-hr"] });
    routes["GET /api/turns/t1"] = {
      body: turn({
        kind: "handoff",
        title: "Draft handoff note",
        note: [
          part("Situation", "Here for pneumonia.", "model"),
          part("Background", "Problems: Diabetes.", "chart"),
          part("Assessment", "Out of range now: Heart rate 110 /min (high).", "chart"),
          part("To do", "Repeat lactate.", "chart"),
        ],
      }),
    };
    const panel = await openChat();
    await waitFor(() => expect(panel.getByRole("button", { name: /Draft handoff note/ })).toBeEnabled());
    fireEvent.click(panel.getByRole("button", { name: /Draft handoff note/ }));
    for (const name of ["Situation", "Background", "Assessment", "To do"]) {
      expect(await panel.findByRole("heading", { name })).toBeVisible();
    }
    expect(panel.getAllByText("Written by the model")).toHaveLength(1);
    expect(panel.getAllByText("Filled from the chart")).toHaveLength(3);
    expect(panel.getAllByText(/Read the notes for any it missed/)).toHaveLength(1);
    fireEvent.click(panel.getByRole("button", { name: "Edit" }));
    expect((panel.getByLabelText("Handoff note") as HTMLTextAreaElement).value).toContain("Situation\nHere for pneumonia.");
  });

  it("shows a summary with the out-of-range results filled from the chart", async () => {
    routes["GET /api/turns/t1"] = {
      body: turn({
        kind: "summary",
        title: "Summarize chart",
        note: [
          { title: "Overview", text: "Here for pneumonia.", source: "model", evidence_refs: ["em-problem-1"] },
          { title: "Out of range now", text: "Heart rate 110 /min (high).", source: "chart", evidence_refs: ["em-hr"] },
        ],
      }),
    };
    const panel = await openChat();
    await send(panel);
    expect(await panel.findByRole("heading", { name: "Chart summary" })).toBeVisible();
    expect(panel.getByText("Heart rate 110 /min (high).")).toBeVisible();
    expect(panel.queryByRole("heading", { name: /Handoff/ })).toBeNull();
    expect(panel.queryByRole("button", { name: "Copy note" })).toBeNull();
  });

  it("says when questions leave for an outside service", async () => {
    routes["GET /api/status"] = { body: serviceStatus([DEEPSEEK]) };
    const panel = await openChat();
    expect(await panel.findByText(/Questions go to DeepSeek/)).toBeVisible();
  });

  it("does not mention an outside service when the model is local", async () => {
    const panel = await openChat();
    await waitFor(() => expect(panel.getByLabelText("Your question")).toBeEnabled());
    expect(panel.queryByText(/Questions go to/)).toBeNull();
  });

  const posted = () => sent.filter((r) => r.method === "POST").map((r) => JSON.parse(r.body!));

  it("lets the visitor choose the model, and remembers it", async () => {
    routes["GET /api/status"] = { body: serviceStatus([DEEPSEEK, LOCAL]) };
    routes["GET /api/turns/t1"] = { body: turn({ model: "Local Mac mini" }) };
    let panel = await openChat();
    expect(await panel.findByRole("radio", { name: "DeepSeek" })).toBeChecked();
    fireEvent.click(panel.getByRole("radio", { name: "Local Mac mini" }));
    expect(panel.queryByText(/Questions go to/)).toBeNull();
    await send(panel);
    expect(await panel.findByText("AI-generated by Local Mac mini. Not reviewed by a person.")).toBeVisible();
    expect(posted()[0].model).toBe("local");
    cleanup();
    panel = await openChat();
    expect(await panel.findByRole("radio", { name: "Local Mac mini" })).toBeChecked();
  });

  it("shows no switch when there is one model", async () => {
    const panel = await openChat();
    await waitFor(() => expect(panel.getByLabelText("Your question")).toBeEnabled());
    expect(panel.queryByRole("radio")).toBeNull();
  });

  it("says which model is down and offers the other without switching by itself", async () => {
    window.localStorage.setItem("chat-model", "local");
    routes["GET /api/status"] = { body: serviceStatus([DEEPSEEK, { ...LOCAL, available: false }]) };
    const panel = await openChat();
    expect(await panel.findByText("Local Mac mini isn’t available")).toBeVisible();
    expect(panel.getByLabelText("Your question")).toBeDisabled();
    expect(panel.getByRole("radio", { name: /Local Mac mini/ })).toBeChecked();
    fireEvent.click(panel.getByRole("button", { name: "Use DeepSeek" }));
    expect(panel.getByRole("radio", { name: "DeepSeek" })).toBeChecked();
    expect(panel.getByText(/Questions go to DeepSeek/)).toBeVisible();
    await send(panel);
    await panel.findByText("Yes, over the last day.");
    expect(posted().map((body) => body.model)).toEqual(["hosted"]);
  });

  it("says so when no model is available", async () => {
    routes["GET /api/status"] = { body: serviceStatus([{ ...DEEPSEEK, available: false }, { ...LOCAL, available: false }]) };
    const panel = await openChat();
    expect(await panel.findByText("No AI model is available")).toBeVisible();
    expect(panel.queryByRole("button", { name: /^Use / })).toBeNull();
    expect(panel.getByRole("button", { name: "Try again" })).toBeEnabled();
  });

  it("offers the other model when one stops part way", async () => {
    window.localStorage.setItem("chat-model", "local");
    routes["GET /api/status"] = { body: serviceStatus([DEEPSEEK, LOCAL]) };
    routes["GET /api/turns/t1"] = { body: turn({ state: "FAILED", output: null, model: "Local Mac mini" }) };
    const panel = await openChat();
    await send(panel);
    fireEvent.click(await panel.findByRole("button", { name: "Ask DeepSeek instead" }));
    await waitFor(() => expect(posted()).toHaveLength(2));
    expect(posted()[1]).toEqual({ ...posted()[0], model: "hosted" });
    expect(panel.getByRole("radio", { name: "DeepSeek" })).toBeChecked();
  });

  const withModel = (sent: object, answered: object) =>
    audit({
      text_deleted: true,
      expires_at: "2027-01-05T08:14:00+00:00",
      steps: audit().steps.map((one) =>
        one.event_type === "model.requested" ? { ...one, details: { ...one.details, ...sent } }
        : one.event_type === "model.responded" ? { ...one, details: answered }
        : one),
    });

  it("shows what the provider says about the model, and what it leaves out", async () => {
    routes["GET /api/turns/t1/audit"] = {
      body: withModel(
        {
          model_id: "deepseek-flash",
          provider_id: "deepseek",
          decoding_params: { temperature: 0, thinking: "disabled", max_tokens: 1500 },
          model_details: { name: "DeepSeek-V4.1-Flash", context_window: 1048576, not_provided: ["parameters", "weights_sha256"] },
        },
        { reply: { finish_reason: "stop", system_fingerprint: "73542ed2" }, token_usage: { prompt_tokens: 1200, completion_tokens: 90, cached_tokens: 1000 } },
      ),
    };
    open("/audit/t1");
    fireEvent.click(await screen.findByRole("button", { name: /Sent to the model/ }));
    expect(screen.getByText("DeepSeek-V4.1-Flash")).toBeVisible();
    expect(screen.getByText("1,048,576 tokens")).toBeVisible();
    expect(screen.getByText("Temperature 0, thinking disabled, up to 1,500 tokens")).toBeVisible();
    expect(screen.getByText("size in parameters, fingerprint of the weights")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: /Answer received/ }));
    expect(screen.getByText("73542ed2")).toBeVisible();
    expect(screen.getByText("Finished normally")).toBeVisible();
    expect(screen.getByText("1,200 read (1,000 from cache), 90 written")).toBeVisible();
  });

  it("describes the weights of a local model", async () => {
    routes["GET /api/turns/t1/audit"] = {
      body: withModel(
        { provider_id: "lmstudio", model_details: { name: "Medgemma", parameters: "4B", quantization: "4bit", format: "mlx", size_bytes: 3434081878 } },
        {},
      ),
    };
    open("/audit/t1");
    fireEvent.click(await screen.findByRole("button", { name: /Sent to the model/ }));
    expect(screen.getByText("4B parameters, 4bit, mlx file, 3.4 GB")).toBeVisible();
  });

  it("shows the fingerprint Curie took of the model files, or says it is out of date", async () => {
    const weights = { files_sha256: "a".repeat(64), weights: [{ name: "model.safetensors", sha256: "b".repeat(64) }], measured_at: "2026-12-29T21:00:00+00:00" };
    let current: object = weights;
    routes["GET /api/turns/t1/audit"] = () => ({ body: withModel({ model_details: { name: "Medgemma", weights: current } }, {}) });
    open("/audit/t1");
    fireEvent.click(await screen.findByRole("button", { name: /Sent to the model/ }));
    expect(screen.getByText("b".repeat(64))).toBeVisible();
    expect(screen.getByText("a".repeat(64))).toBeVisible();
    current = { out_of_date: true, measured_at: weights.measured_at };
    fireEvent.click(screen.getByRole("button", { name: "Verify again" }));
    expect(await screen.findByText(/Out of date/)).toBeVisible();
  });

  it("does not guess the parts of an older handoff note", async () => {
    const findings = ["One.", "Two.", "Three.", "Heart rate 74 /min."].map((text) => ({ text, evidence_refs: ["em-hr"] }));
    routes["GET /api/turns/t1"] = { body: turn({ kind: "handoff", note: null, output: { ...turn().output, findings } }) };
    const panel = await openChat();
    await send(panel);
    expect(await panel.findByText("Heart rate 74 /min.")).toBeVisible();
    expect(panel.queryByRole("heading", { name: "To do" })).toBeNull();
  });

  it("closes with Escape and returns focus to the button", async () => {
    const panel = await openChat();
    fireEvent.keyDown(panel.getByLabelText("Your question"), { key: "Escape" });
    await waitFor(() => expect(screen.getByRole("button", { name: "Ask AI" })).toHaveFocus());
  });
});

describe("audit record", () => {
  it("shows what code worked out before the model ran", async () => {
    routes["GET /api/turns/t1/audit"] = { body: audit({ facts: ["Out of range now: Heart rate 110 /min (high)."] }) };
    open("/audit/t1");
    fireEvent.click(await screen.findByRole("button", { name: /Sent to the model/ }));
    expect(screen.getByText("Out of range now: Heart rate 110 /min (high).")).toBeVisible();
  });

  it("shows the steps, the answer, the checks and the proof", async () => {
    open("/audit/t1");
    expect(await screen.findByText("Not reviewed by a person")).toBeVisible();
    expect(screen.getByText("11 steps, in order")).toBeVisible();
    expect(screen.getByText("Yes, over the last day.")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: /Sent to the model/ }));
    expect(screen.getByText("Heart rate rose from 88 /min to 110 /min.")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: /Safety checks ran/ }));
    expect(screen.getByText("Trends match the chart")).toBeVisible();
    expect(screen.getByText("1 warning")).toBeVisible();
    expect(screen.getByText("Seal is signed by Curie")).toBeVisible();
  });

  it("points at the changed step of a tampered record", async () => {
    const body = audit({ altered: true, sample: true });
    body.steps[6] = step(6, "structured_output.validated", { finding_count: 2 }, false);
    body.verification = { ...body.verification, status: "TAMPERED", checks: { ...body.verification.checks, chain: "FAILED" } };
    routes["GET /api/turns/t1/audit"] = { body };
    open("/audit/t1");
    expect(await screen.findByText("Tampered")).toBeVisible();
    expect(screen.getByText(/changed one number in this copy on purpose/)).toBeVisible();
    expect(screen.getByText("Changed after sealing")).toBeVisible();
  });

  it("explains deleted text and a check that did not run", async () => {
    const body = audit({ text_deleted: true, question: null, title: null, sources: [], output: null });
    body.verification.checks.content_refs = "NOT_RUN";
    routes["GET /api/turns/t1/audit"] = { body };
    open("/audit/t1");
    expect(await screen.findByRole("heading", { level: 1, name: "Question deleted" })).toBeVisible();
    expect(screen.getByText("Not run")).toBeVisible();
    expect(screen.getAllByText(/deleted on 5 Jan 2027/)).toHaveLength(2);
  });

  it("says so when the record belongs to another browser", async () => {
    routes["GET /api/turns/t1/audit"] = { status: 404, body: { detail: { code: "not_found", message: "x" } } };
    open("/audit/t1");
    expect(await screen.findByText("This record isn’t available in this browser.")).toBeVisible();
  });
});

describe("activity", () => {
  it("lists this browser's records and the public samples", async () => {
    const row = { ...turn(), verification_status: "VERIFIED", checks: { total: 12, passed: 11, warnings: 1 } };
    routes["GET /api/turns"] = {
      body: { turns: [row], samples: [{ ...row, id: "s1", title: "Summarize chart", sample: true, altered: true, verification_status: "TAMPERED" }] },
    };
    open("/activity");
    expect(await screen.findByRole("link", { name: "Is she getting worse?" })).toHaveAttribute("href", "/audit/t1");
    expect(screen.getByText("Tampered")).toBeVisible();
    expect(screen.getAllByText("1 warning")).toHaveLength(2);
  });
});
