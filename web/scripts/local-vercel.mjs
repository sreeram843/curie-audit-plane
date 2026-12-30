// Serves dist/ and api/proxy.ts on this computer with vercel.json's headers and rewrites.
// A stand-in for trying the hosted setup without a Vercel account. Not Vercel itself.
//   CAP_CHAT_API=http://127.0.0.1:8096 CAP_CHAT_TOKEN=... node scripts/local-vercel.mjs 5196
import { readFile } from "node:fs/promises";
import { createServer } from "node:http";
import path from "node:path";
import * as proxy from "../api/proxy.ts";

const root = path.resolve(import.meta.dirname, "..");
const config = JSON.parse(await readFile(path.join(root, "vercel.json"), "utf8"));
const TYPES = { ".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".woff2": "font/woff2", ".woff": "font/woff" };
const port = Number(process.argv[2] ?? 5196);

createServer(async (req, res) => {
  const url = new URL(req.url, `http://127.0.0.1:${port}`);
  for (const { key, value } of config.headers[0].headers) res.setHeader(key, value);
  if (url.pathname.startsWith("/api/")) {
    const handler = proxy[req.method];
    if (!handler) return res.writeHead(405).end();
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const target = new URL(`/api/proxy?path=${encodeURIComponent(url.pathname.slice(5))}`, url);
    const reply = await handler(new Request(target, { method: req.method, headers: req.headers, body: chunks.length ? Buffer.concat(chunks) : undefined }));
    return res.writeHead(reply.status, Object.fromEntries(reply.headers)).end(Buffer.from(await reply.arrayBuffer()));
  }
  const dist = path.join(root, "dist");
  const file = path.join(dist, path.normalize(url.pathname));
  const asset = TYPES[path.extname(file)] && file.startsWith(dist + path.sep) ? await readFile(file).catch(() => null) : null;
  res.setHeader("Content-Type", asset ? TYPES[path.extname(file)] : TYPES[".html"]);
  res.end(asset ?? (await readFile(path.join(dist, "index.html"))));
}).listen(port, "127.0.0.1", () => console.log(`http://127.0.0.1:${port}`));
