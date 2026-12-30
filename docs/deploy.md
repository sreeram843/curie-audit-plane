# Hosting the chart chat

**Online since 2026-12-29 with the owner's go-ahead: https://curie-chart-chat.vercel.app, MedGemma only.** Any new step
marked PUBLIC still needs their go-ahead. To take it down, run `install.sh close-tunnel` on the Mac mini (stops the chat) and
turn on Vercel's login protection for all deployments (hides the site).

```
visitor -> website on Vercel -> /api go-between on Vercel -> tunnel -> chat-only backend on the Mac mini -> model
```

| Part | File | What it does |
|---|---|---|
| Website | `web/`, `web/vercel.json` | Static pages, security headers, asks search engines not to list it |
| Go-between | `web/api/proxy.ts` | Adds the token on the server, passes on only known chat calls and the visitor's own cookie |
| Backend | `curie-audit-plane serve-chat` | Chat routes only, this computer only, refuses anything without the token before reading it |
| Service | `deploy/mac-mini/install.sh` | Starts the backend at login and restarts it if it stops |

The staff console, MIMIC demo and admin routes are not part of this backend.

## Try it on one computer

```bash
curie-audit-plane serve-chat --port 8096
cd web && npm run build
CAP_CHAT_API=http://127.0.0.1:8096 CAP_CHAT_TOKEN=... node scripts/local-vercel.mjs 5196
```

`local-vercel.mjs` imitates Vercel's rewrites and headers. It is not Vercel, so check the first real deployment too.

## Steps to go live

1. **Mac mini.** Copy this repository there and run `deploy/mac-mini/install.sh install`. It downloads Python packages,
   makes a token in `~/curie-chat/.env` and starts the service. Check the model name in that file.
2. From `~/curie-chat`, run `venv/bin/curie-audit-plane chat-samples` for the samples every visitor sees, and
   `venv/bin/curie-audit-plane fingerprint-model MODEL FOLDER` for the weights fingerprint.
3. Set the Mac mini to start up after a power failure and to log in by itself. The service and LM Studio both need a
   logged-in user. Automatic login lets anyone at the machine use it, so decide whether that is acceptable.
4. **PUBLIC: tunnel.** Put the ngrok program at `~/curie-chat/bin/ngrok`, sign it in with
   `~/curie-chat/bin/ngrok config add-authtoken YOUR_TOKEN`, then run `deploy/mac-mini/install.sh tunnel`. The address is
   on the open internet; the token is what protects it. Undo: `install.sh close-tunnel`. ngrok can read what passes
   through it. Its free plan stops at 20,000 requests or 1 GB a month and then blocks everything until the next month.
5. **PUBLIC: Vercel.** Create a project with Root Directory `web`, and leave "Include files outside the root directory"
   on, because the pages use `fixtures/chat`. Set `CAP_CHAT_API` (the tunnel address) and `CAP_CHAT_TOKEN`. Never start
   either name with `VITE_`: those end up in the browser. Keep Vercel's login protection on for the first check.
6. Open the site, ask one question with each model, open its audit page, then stop the backend and check that the site
   says the chat is unavailable.

## Before strangers can use it

- **Limits.** 20 questions an hour per browser, 40 per network (clearing cookies does not reset it) and 200 for everyone.
  The network count is a scrambled mark kept in memory only, so a restart clears it. Nothing limits plain page requests,
  which count towards ngrok's 20,000: add a rate limit in Vercel's firewall.
- **Mac mini off.** The site says the chat is unavailable and the charts still work. DeepSeek cannot take over, because
  the backend that calls it and keeps the records is on the same computer.
- **DeepSeek** is off in `chat.env.example`. Turning it on lets strangers' questions use a paid key.
- **Paper.** If the journal reviews anonymously, a public site with the author's name could matter.
- **Vercel's plan.** Check that its terms allow this use. The pages read on 2026-12-29 did not settle it.
- **Backups.** Records and the signing key exist only on the Mac mini.

## Changing the token

Set the new value in `~/curie-chat/.env` and in Vercel, then restart the service and redeploy. The chat is unavailable in
between.
