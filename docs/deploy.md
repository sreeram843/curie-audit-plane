# Hosting the chart chat

**Nothing here has been put online. Publishing needs the owner's go-ahead for each step marked PUBLIC.**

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
4. **PUBLIC: tunnel.** `tailscale funnel --bg --https=443 http://127.0.0.1:8096`. The address is on the open internet;
   the token is what protects it. Undo: `tailscale funnel reset`, which clears every Funnel setting on that computer.
   Tailscale's page contradicts itself about which Mac versions support this, so check first.
5. **PUBLIC: Vercel.** Create a project with Root Directory `web`, and leave "Include files outside the root directory"
   on, because the pages use `fixtures/chat`. Set `CAP_CHAT_API` (the tunnel address) and `CAP_CHAT_TOKEN`. Never start
   either name with `VITE_`: those end up in the browser. Keep Vercel's login protection on for the first check.
6. Open the site, ask one question with each model, open its audit page, then stop the backend and check that the site
   says the chat is unavailable.

## Before strangers can use it

- **Limits.** 20 questions an hour per browser, but clearing cookies resets that. The real cap is 200 an hour for
  everyone, so one person can use it up. Add a rate limit in Vercel's firewall.
- **DeepSeek** is off in `chat.env.example`. Turning it on lets strangers' questions use a paid key.
- **Paper.** If the journal reviews anonymously, a public site with the author's name could matter.
- **Vercel's plan.** Check that its terms allow this use. The pages read on 2026-12-29 did not settle it.
- **Backups.** Records and the signing key exist only on the Mac mini.

## Changing the token

Set the new value in `~/curie-chat/.env` and in Vercel, then restart the service and redeploy. The chat is unavailable in
between.
