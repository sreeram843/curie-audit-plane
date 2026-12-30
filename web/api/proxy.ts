// Runs on Vercel, not in the browser. Passes chat calls to the audit backend and adds the token, which
// visitors must never see. Set CAP_CHAT_API and CAP_CHAT_TOKEN in the Vercel project, never as VITE_ values.
declare const process: { env: Record<string, string | undefined> };

const MAX_BODY = 8192;
const ID = "[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}";
const ALLOWED: Record<string, RegExp> = {
  GET: new RegExp(`^(?:status|turns|turns/${ID}(?:/(?:audit|record))?)$`),
  POST: /^turns$/,
  DELETE: new RegExp(`^turns/${ID}$`),
};

const answer = (status: number, code: string, message: string) =>
  Response.json({ detail: { code, message } }, { status, headers: { "Cache-Control": "no-store" } });
const unreachable = () => answer(502, "unreachable", "The audit service can’t be reached.");

/** The backend's address, if it is set and encrypted. Plain http is only for a trial on one computer. */
function backend(): string | null {
  try {
    const url = new URL(process.env.CAP_CHAT_API ?? "");
    return url.protocol === "https:" || (url.protocol === "http:" && url.hostname === "127.0.0.1") ? url.origin : null;
  } catch {
    return null;
  }
}

/** The visitor's network, scrambled with the token as the key. The backend counts with it; no address is passed on. */
async function networkMark(ip: string, token: string): Promise<string> {
  let network = ip;
  if (ip.includes(":")) {
    // The first four groups of an IPv6 address are the network; the rest changes from device to device.
    const [head, tail] = ip.split("::");
    const left = head ? head.split(":") : [];
    const right = tail ? tail.split(":") : [];
    const all = tail === undefined ? left : [...left, ...Array(Math.max(0, 8 - left.length - right.length)).fill("0"), ...right];
    network = all.slice(0, 4).map((group) => (parseInt(group, 16) || 0).toString(16)).join(":");
  }
  const bytes = new TextEncoder();
  const key = await crypto.subtle.importKey("raw", bytes.encode(token), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const mark = await crypto.subtle.sign("HMAC", key, bytes.encode(network));
  return [...new Uint8Array(mark)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

async function pass(request: Request): Promise<Response> {
  const { method } = request;
  const url = new URL(request.url);
  // vercel.json sends the path as a parameter. If the original address is kept instead, read it from there.
  const path = url.searchParams.get("path") ?? url.pathname.replace(/^\/api\//, "");
  if (!ALLOWED[method]?.test(path)) return answer(404, "not_found", "There is nothing here.");
  if (request.headers.get("sec-fetch-site") === "cross-site") return answer(403, "refused", "Use this from its own page.");

  let body: string | undefined;
  if (method === "POST") {
    if (request.headers.get("content-type")?.split(";")[0].trim() !== "application/json") {
      return answer(415, "refused", "Send JSON.");
    }
    body = await request.text();
    if (new TextEncoder().encode(body).length > MAX_BODY) return answer(413, "refused", "That is too long.");
  }

  const origin = backend();
  const token = process.env.CAP_CHAT_TOKEN;
  if (!origin || !token) return unreachable();
  const visitor = /(?:^|;\s*)(curie_visitor=[\w-]+)/.exec(request.headers.get("cookie") ?? "")?.[1];
  try {
    const reply = await fetch(`${origin}/chat/${path}`, {
      method,
      body,
      redirect: "manual",
      signal: AbortSignal.timeout(12_000),
      headers: {
        Authorization: `Bearer ${token}`,
        "X-Forwarded-Proto": "https",
        // Vercel sets x-real-ip itself and overwrites one sent by a visitor.
        "X-Visitor-Network": await networkMark(request.headers.get("x-real-ip") ?? "unknown", token),
        "ngrok-skip-browser-warning": "1",
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
        ...(visitor ? { Cookie: visitor } : {}),
      },
    });
    const json = reply.headers.get("content-type")?.startsWith("application/json");
    // Anything else is the tunnel or a wrong token speaking, not an answer for the visitor.
    if (reply.status !== 204 && (!json || reply.status === 401 || reply.status === 403)) return unreachable();
    const headers = new Headers({ "Cache-Control": "no-store" });
    if (json) headers.set("Content-Type", "application/json");
    const cookie = reply.headers.get("set-cookie");
    if (cookie) headers.set("Set-Cookie", cookie);
    return new Response(reply.status === 204 ? null : await reply.text(), { status: reply.status, headers });
  } catch {
    return unreachable();
  }
}

export const GET = pass;
export const POST = pass;
export const DELETE = pass;
