import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "./api";

function respond(status: number, body: string) {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(body, { status, statusText: "Bad" })));
}

describe("api errors", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("names the decision already on record", async () => {
    respond(409, JSON.stringify({ detail: { code: "already_reviewed", message: "already decided", human_action: "REJECT" } }));
    await expect(api("/x")).rejects.toThrow("already decided (REJECT)");
  });

  it("reads plain details and falls back to the raw body", async () => {
    respond(403, JSON.stringify({ detail: "insufficient role" }));
    await expect(api("/x")).rejects.toThrow(/^insufficient role$/);
    respond(502, "upstream down");
    await expect(api("/x")).rejects.toThrow("upstream down");
    respond(500, "");
    await expect(api("/x")).rejects.toThrow("Bad");
  });
});
