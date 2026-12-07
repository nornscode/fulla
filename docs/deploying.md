# Deploying

One Fly app, `fulla`, always on. Changes land through pull requests; GitHub Actions lints and tests each one, and a merge to `main` that passes is deployed from the committed tree. The deploy step needs a `FLY_API_TOKEN` repository secret, made once with `fly tokens create deploy -a fulla`, and does nothing until it exists. For a deploy by hand, from a clean checkout of `main`:

```bash
fly deploy
```

Its volume at `/data` holds facts, calendars, the reminder index, and the channel's record of what it has posted.

## Always on

Fulla is one Fly machine that never stops for being idle (`min_machines_running = 1`, `auto_stop_machines = 'off'`). Its SDK worker holds one connection to Norns the whole time, declares its tools when it starts, and upserts the agent definitions then; a deploy restarts it, and the restart is the release. On a deploy Fly sends SIGINT, and the worker drains for `NORNS_SHUTDOWN_TIMEOUT` (50s) within `kill_timeout` (60s): no new work, the tasks in hand finished and reported. A task Norns sends during the restart waits for the worker to come back.

**Norns tells the channel.** A run webhook POSTs to `/norns/events` when a run parks on a question, completes, or fails, signed Stripe-style. The channel posts questions with buttons and relays outputs. On start it asks Norns for any question still parked, in case a delivery came during a restart.

**Telegram delivers your messages.** The app sets the bot's webhook to `/telegram` at startup, with a secret token derived from the run webhook's secret, so there is one secret to store and nothing to rotate by hand. Nothing polls.

**Or the Signal machine does.** signal-cli must stay connected through Fulla's deploys, so it runs on its own always-on machine, and a forwarder beside it POSTs each message to `/signal`, signed with a secret derived the same way, keeping it until Fulla answers.

**A box running egdir says when Claude needs you.** The box's Claude Code hook (`egdir-notify`) POSTs its events to `/egdir/hook` with `Authorization: Bearer $EGDIR_NOTIFY_SECRET`, the same value the box holds in `~/.config/egdir/env`. A question or permission prompt becomes one line to you ("norns on box is waiting: Claude needs your permission to use Bash") and starts no run; answering is a message to Fulla, which types it into the window with that machine's tmux tools. A finished turn is not relayed, since the hook fires for every Claude session in tmux on the box, yours included. `fly secrets set -a fulla EGDIR_NOTIFY_SECRET=…` turns the route on.

Register the run webhook once, after the first deploy, with the hosted `NORNS_URL` and `NORNS_API_KEY` in the environment:

```bash
uv run fulla-register-channel --url https://fulla.fly.dev --fly-app fulla
```

It creates the run webhook and stores its secret on the app.

To test: `GET /api/v1/tools` lists Fulla's tools while the worker is connected, and `GET https://fulla.fly.dev/` answers `{"ok": true}`. `POST /api/v1/run_webhooks/<id>/test` delivers a sample event and reports what the app answered. Send the bot a message and `fly logs` shows the update arrive and the run event.

Locally, `uv run fulla` runs the worker all the time and long-polls Telegram, with run events arriving over HTTP from the local Norns. Use a second bot for local dev: Telegram allows one of webhook or polling per bot, and production holds the webhook on the real one. `uv run fulla` deletes the webhook on whichever bot its token names, so never point it at the production token.
