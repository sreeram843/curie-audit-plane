import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AskPanel, QuestionAnswer } from "./AskPanel";
import { api } from "./api";

vi.mock("./api", () => ({ api: vi.fn() }));
const mockedApi = vi.mocked(api);

const encounters = {
  enabled: true,
  encounters: [
    { encounter_id: "enc-uuid-1", label: "Female, 63", counts: { Condition: 1, MedicationRequest: 2, Observation: 3 } },
  ],
};

function show(onAsked = vi.fn()) {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AskPanel onAsked={onAsked} />
    </QueryClientProvider>,
  );
  return onAsked;
}

describe("AskPanel", () => {
  beforeEach(() => {
    mockedApi.mockReset();
  });

  it("sends the chosen encounter and question, then opens the record", async () => {
    mockedApi.mockImplementation(async (path) =>
      path === "/encounters" ? encounters : { transaction: { transaction_id: "tx-9" } },
    );
    const onAsked = show();
    fireEvent.change(await screen.findByLabelText("Encounter"), { target: { value: "enc-uuid-1" } });
    fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Did it recover?" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));
    await waitFor(() => expect(onAsked).toHaveBeenCalledWith("tx-9"));
    const call = mockedApi.mock.calls.find(([path]) => path === "/transactions/ask");
    expect(JSON.parse(String(call?.[1]?.body))).toEqual({ encounter_id: "enc-uuid-1", question: "Did it recover?" });
  });

  it("is absent when no dataset is configured", async () => {
    mockedApi.mockResolvedValue({ enabled: false, encounters: [] });
    show();
    await waitFor(() => expect(mockedApi).toHaveBeenCalled());
    expect(screen.queryByLabelText("Question")).toBeNull();
  });

  it("shows a failed request", async () => {
    mockedApi.mockImplementation(async (path) => {
      if (path === "/encounters") return encounters;
      throw new Error("encounter not found");
    });
    show();
    fireEvent.change(await screen.findByLabelText("Encounter"), { target: { value: "enc-uuid-1" } });
    fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Why?" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));
    expect((await screen.findByRole("alert")).textContent).toBe("encounter not found");
  });
});

describe("QuestionAnswer", () => {
  it("resolves citations and marks unknown ones", () => {
    render(
      <QuestionAnswer
        question="Did it recover?"
        output={{ summary: "Yes.", findings: [{ text: "Creatinine fell.", evidence_refs: ["obs-1", "obs-x"] }] }}
        sources={[{ id: "obs-1", type: "Observation", label: "Creatinine 1.0 mg/dL" }]}
      />,
    );
    const cited = screen.getByRole("list", { name: "Cited records" }).textContent;
    expect(cited).toContain("Creatinine 1.0 mg/dL");
    expect(cited).toContain("Not in the records given to the model");
  });
});
