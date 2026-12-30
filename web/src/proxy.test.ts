// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import config from "../vercel.json";
import { DELETE, GET, POST } from "../api/proxy";

const ID = "0b9e3c5e-8a0f-4a51-9d0f-0d9a7a4c2b11";
let calls: { url: string; init: RequestInit }[];
let reply: () => Response | Promise<Response>;

beforeEach(() => {
  calls = [];
  reply = () => Response.json({ ok: true });
  vi.stubEnv("CAP_CHAT_API", "https://backend.example");
  vi.stubEnv("CAP_CHAT_TOKEN", "secret-token");
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    calls.push({ url: String(url), init });
    return reply();
  });
});
afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

const request = (path: string, init: RequestInit = {}) =>
  new Request(`https://site.example/api/proxy?path=${encodeURIComponent(path)}`, init);
const ask = (body: string, headers: Record<string, string> = {}) =>
  POST(request("turns", { method: "POST", body, headers: { "Content-Type": "application/json", ...headers } }));
const sent = () => new Headers(calls[0].init.headers);

describe("the go-between on Vercel", () => {
  it.each(["status", "turns", `turns/${ID}`, `turns/${ID}/audit`, `turns/${ID}/record`])("passes on GET %s", async (path) => {
    expect((await GET(request(path))).status).toBe(200);
    expect(calls[0].url).toBe(`https://backend.example/chat/${path}`);
    expect(sent().get("authorization")).toBe("Bearer secret-token");
  });

  it("works when Vercel keeps the original address", async () => {
    await GET(new Request("https://site.example/api/status"));
    expect(calls[0].url).toBe("https://backend.example/chat/status");
  });

  it.each(["", "proxy", "../transactions", "turns/../../transactions", "turns/x", "//evil.example", `turns/${ID}/audit/x`, "status?x=1", "%2e%2e/transactions"])(
    "refuses %j", async (path) => {
      expect((await GET(request(path))).status).toBe(404);
      expect(calls).toEqual([]);
    });

  it("allows each method only where it belongs", async () => {
    expect((await DELETE(request(`turns/${ID}`, { method: "DELETE" }))).status).toBe(200);
    expect((await DELETE(request("turns", { method: "DELETE" }))).status).toBe(404);
    expect((await POST(request("status", { method: "POST", body: "{}", headers: { "Content-Type": "application/json" } }))).status).toBe(404);
  });

  it("passes on only the visitor's own cookie and nothing else about them", async () => {
    await ask("{}", { cookie: "other=1; curie_visitor=abc_-123; x=2", authorization: "Bearer mine", "x-forwarded-for": "203.0.113.9", "user-agent": "Browser" });
    expect(sent().get("cookie")).toBe("curie_visitor=abc_-123");
    expect(sent().get("authorization")).toBe("Bearer secret-token");
    expect(sent().get("x-forwarded-proto")).toBe("https");
    expect(sent().has("x-forwarded-for")).toBe(false);
    expect(sent().has("user-agent")).toBe(false);
  });

  it("sends a scrambled network mark, never the address", async () => {
    const mark = async (ip?: string) => {
      calls = [];
      await ask("{}", ip ? { "x-real-ip": ip } : {});
      return sent().get("x-visitor-network");
    };
    const one = await mark("203.0.113.9");
    expect(one).toMatch(/^[0-9a-f]{64}$/);
    expect(await mark("203.0.113.9")).toBe(one);
    expect(await mark("203.0.113.10")).not.toBe(one);
    // One home gets a whole IPv6 block, so the last half must not matter.
    expect(await mark("2001:db8:1:2::1")).toBe(await mark("2001:db8:1:2:ffff:0:0:9"));
    expect(await mark("2001:db8:1:3::1")).not.toBe(await mark("2001:db8:1:2::1"));
    expect(await mark()).toMatch(/^[0-9a-f]{64}$/);
    expect(JSON.stringify([...sent()])).not.toContain("203.0.113");
  });

  it("skips ngrok's warning page", async () => {
    await GET(request("status"));
    expect(sent().get("ngrok-skip-browser-warning")).toBe("1");
  });

  it("refuses posts that are too long or could come from another site's form", async () => {
    expect((await ask("x".repeat(8193))).status).toBe(413);
    expect((await ask("{}", { "Content-Type": "text/plain" })).status).toBe(415);
    expect((await ask("{}", { "sec-fetch-site": "cross-site" })).status).toBe(403);
    expect(calls).toEqual([]);
  });

  it("returns the answer, its status and the visitor cookie, but no other headers", async () => {
    reply = () => new Response('{"id":"1"}', { status: 202, headers: { "Content-Type": "application/json", "Set-Cookie": "curie_visitor=a; Secure", Server: "mini" } });
    const answer = await ask("{}");
    expect(answer.status).toBe(202);
    expect(await answer.json()).toEqual({ id: "1" });
    expect(answer.headers.get("set-cookie")).toBe("curie_visitor=a; Secure");
    expect(answer.headers.get("cache-control")).toBe("no-store");
    expect(answer.headers.has("server")).toBe(false);
  });

  it("passes on an empty answer", async () => {
    reply = () => new Response(null, { status: 204 });
    expect((await DELETE(request(`turns/${ID}`, { method: "DELETE" }))).status).toBe(204);
  });

  it.each([
    ["the backend is off", () => Promise.reject(new TypeError("connect ECONNREFUSED 10.0.0.1"))],
    ["the tunnel answers with its own page", () => new Response("<html>secret host</html>", { status: 502, headers: { "Content-Type": "text/html" } })],
    ["the token is wrong", () => Response.json({ detail: "not allowed" }, { status: 401 })],
    ["the address moves", () => new Response(null, { status: 302, headers: { Location: "https://evil.example" } })],
  ])("gives one plain message when %s", async (_, answer) => {
    reply = answer as typeof reply;
    const got = await GET(request("status"));
    expect(got.status).toBe(502);
    expect(await got.json()).toEqual({ detail: { code: "unreachable", message: "The audit service can’t be reached." } });
    expect(calls[0].init.redirect).toBe("manual");
  });

  it.each([["", "secret"], ["http://backend.example", "secret"], ["https://backend.example", ""]])("stays closed when it is not set up (%j, %j)", async (api, token) => {
    vi.stubEnv("CAP_CHAT_API", api);
    vi.stubEnv("CAP_CHAT_TOKEN", token);
    expect((await GET(request("status"))).status).toBe(502);
    expect(calls).toEqual([]);
  });
});

describe("vercel.json", () => {
  it("sends chat calls to the go-between and every other page to the app", () => {
    expect(config.rewrites).toEqual([
      { source: "/api/:path*", destination: "/api/proxy?path=:path*" },
      { source: "/((?!api/).*)", destination: "/index.html" },
    ]);
  });

  it("keeps the page from being framed, indexed or talking to other sites", () => {
    const headers = Object.fromEntries(config.headers[0].headers.map(({ key, value }) => [key, value]));
    expect(headers["Content-Security-Policy"]).toContain("connect-src 'self'");
    expect(headers["Content-Security-Policy"]).toContain("frame-ancestors 'none'");
    expect(headers["Content-Security-Policy"]).not.toContain("unsafe");
    expect(headers["X-Robots-Tag"]).toBe("noindex");
  });
});
