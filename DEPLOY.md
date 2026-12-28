# Deploying Company Brain

## Deploy the write-up to Netlify

`site/` is a plain static site — no build step, no dependencies.

1. [netlify.com](https://www.netlify.com) → **Add new site → Import an existing project → Deploy with GitHub**.
2. Pick this repo.
3. Build command: leave blank. Publish directory: `site`.
4. Deploy — Netlify gives you a `*.netlify.app` URL immediately, and redeploys automatically on every push to `main`.

## Deploy the live app (so it's reachable from any device, not just your machine)

The app itself needs a real Python process running somewhere, not just static files — this repo includes a `render.yaml` for [Render](https://render.com)'s free tier:

1. [render.com](https://render.com) → **New → Blueprint** → connect this repo. Render reads `render.yaml` automatically and sets everything up (start command, port).
2. Deploy — you get a public `https://company-brain-xxxx.onrender.com` URL, live in a couple of minutes.

Two honest caveats about the free tier:
- **It sleeps.** No traffic for ~15 min → it spins down; the next visit takes a few seconds to wake back up. Fine for someone reviewing a demo, not fine for anything latency-sensitive.
- **The disk isn't persistent.** Every restart re-reads `data/` from the repo (so browsing/asking always works), but a fresh *editor* login gets generated each time — check that deploy's **Logs** tab in Render for the current username/password rather than reusing an old one. Reading needs no login at all, so this only matters if you want to demo uploading or editing live.

Locally, `python3 -m brain serve` still defaults to `127.0.0.1` (your machine only) unless you pass `--host 0.0.0.0` yourself — nothing about local use changed.
