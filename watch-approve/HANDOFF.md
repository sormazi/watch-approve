# Developer handoff: Claude Approve

This is the working handoff for the next developer. The user-facing setup guide
is [`README.md`](README.md); this document records status, design contracts,
test evidence, known limitations and the work that remains.

## Current status

The three components are implemented and work together in local end-to-end
tests:

1. `hook/watch_hook.py` - Claude Code `PermissionRequest` hook.
2. `relay/relay_server.py` - stdlib HTTP relay holding requests and decisions.
3. `watch/` - Tizen 5.5 wearable web app, plus `watch/config.xml`.

The implementation has **not yet been installed or exercised on a physical
Galaxy Watch 3**, and the hook has not yet been tried in a live Claude Code
session. Those are the main remaining validation steps. The Tizen certificate
and sideload procedure is documented in README section 4.

Local verification completed before this commit:

* Hook/relay flow, auth, CORS, expiry, queueing, retries and fail-safe paths:
  84 checks passed.
* `fake_request.sh` and `test_hook.sh`: script checks passed.
* Headless Chromium driving `watch/index.html` against a live relay: 69 browser
  checks passed, including approve/deny, two-request queue, timeout expiry,
  token rejection, relay-down state and rapid double taps.
* Static audit: Python compiles, hook output constants match the contract,
  JavaScript parses, no ES2020 tokens in watch JS, no unsupported CSS helpers,
  `config.xml` attributes present, `icon.png` is a valid 117x117 PNG.

The temporary test harness lived in an untracked `.test/` directory and was
removed before commit. If the code changes, add focused tests (preferably
committed) for the changed path; the browser suite in particular had no
permanent home in this repo.

`index.html` and `preview.png` at the workspace root are unrelated to this
project and were intentionally not committed.

## How the flow works

```
Claude Code -> hook -> POST /requests -> relay
watch polls GET /requests/pending every 2 s
tap Approve/Deny -> POST /requests/<id>/decision -> relay
hook polls GET /requests/<id> every 1 s -> prints allow/deny JSON
no answer within hook_wait_seconds -> print nothing, exit 0
```

Defaults: `hook_wait_seconds` 75, Claude Code hook `timeout` 90, relay pending
TTL 120 s, relay retention 10 min. The hook deadline starts before the POST.
A request can remain pending on the relay for up to 45 s after the hook gave up;
the watch will show it until 120 s, but a late decision can no longer affect
Claude Code. Tapping a stale request returns HTTP 409 and moves the app on.

## File map

| Path | Role |
| --- | --- |
| `config.json` | Shared hook/relay settings and shared token (placeholder committed). |
| `hook/watch_hook.py` | Stdin event -> relay POST -> poll -> exact stdout JSON or silent exit 0. |
| `relay/relay_server.py` | `ThreadingHTTPServer`, in-memory `RequestStore`, reaper, CORS, auth, logging. |
| `watch/config.xml` | Tizen wearable widget manifest (`required_version="5.5"`). |
| `watch/index.html` | Idle/request/feedback/toast markup. |
| `watch/css/style.css` | 360x360 round UI; Chromium 69-safe CSS. |
| `watch/js/config.js` | `RELAY_URL` and `TOKEN` constants. |
| `watch/js/app.js` | Polling, queue/reconcile, countdown, decisions, vibration, rotary/back keys. |
| `scripts/make_icon.py` | Stdlib PNG writer for `watch/icon.png` (run before packaging). |
| `scripts/fake_request.sh` | Creates a fake request and polls until decided/expired. |
| `scripts/test_hook.sh` | Pipes a sample event into the hook and prints stdout/exit code. |

## Contracts to preserve

### Hook stdout contract

Allow (exactly this JSON plus newline, exit 0):

```json
{"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":"allow"}}}
```

Deny (exactly this JSON plus newline, exit 0):

```json
{"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":"deny","message":"Denied from watch"}}}
```

No decision: nothing on stdout, exit 0.

Nothing else may ever go to stdout. Diagnostics must stay on stderr and must
not include the token. The top-level `except BaseException` and `sys.exit(0)`
are deliberate: no malformed input, relay failure or unexpected exception may
make Claude Code fail or auto-approve.

Other hook invariants:

* Config is loaded from `<project root>/config.json` relative to the script's
  `__file__`, never the current working directory.
* `urllib.request.ProxyHandler({})` deliberately ignores environment proxies so
  traffic to a LAN relay (and the token) does not go through a proxy.
* The POST has a 5 s timeout; status polls run every 1 s, each bounded by both
  the 5 s request timeout and the overall deadline. A status-network error
  ends the wait immediately (fail-safe, no retry).
* Summaries: Bash command; `Edit`/`Write <file_path>` for edit tools
  (`NotebookEdit` also checks `notebook_path`); WebFetch URL; otherwise
  `tool_name + compact JSON`, truncated to 300 characters.
* Request body field names are `tool_name`, `summary`, `cwd`, `session_id`;
  the relay requires all four to be strings.

### Relay API and auth

* `GET /health` -> 200 `{"ok":true}`, no token.
* `OPTIONS` -> 204, no token, CORS headers on every response.
* `POST /requests` -> 201 `{"id":"<uuid>"}`.
* `GET /requests/pending` -> 200 `{"requests":[...]}`, oldest first, public
  fields only (`id`, `tool_name`, `summary`, `cwd`, `created_at`).
* `POST /requests/<id>/decision` -> 200, or 404 unknown, 409 already
  decided/expired, 400 invalid payload.
* `GET /requests/<id>` -> 200 `{"id","status"}` (`pending|allow|deny|expired`)
  or 404.
* Every other request requires `X-Token`, compared with
  `hmac.compare_digest`. Bodies are capped at 64 KiB.
* Request logging: exactly one stdout line per request
  (`YYYY-MM-DDTHH:MM:SSZ METHOD /path STATUS`). Never log headers, bodies, query
  strings or tokens. Startup/warnings go to stderr.
* `ThreadingHTTPServer` serves requests concurrently; `RequestStore` state is
  guarded by a single lock. Expiry is enforced lazily on every store operation
  and by a 1 s reaper thread.
* `-12`/certificate errors and other install failures are Tizen-side; see
  README 5.2.

### Watch app constraints

* Target browser is Chromium ~69 on Tizen 5.5. Do not use optional chaining
  (`?.`), nullish coalescing (`??`), class fields, top-level `await`, or modern
  CSS such as flex `gap`, `inset`, `clamp()/min()/max()`. `fetch`, promises,
  arrow functions, `let`/`const`, template literals and `AbortController` are
  available; `fetchJSON` also has a `setTimeout` fallback for environments
  without `AbortController`.
* All `tizen.*` calls are inside `try/catch` so the same page works in a desktop
  browser. Vibration uses `navigator.vibrate([200, 100, 200])` and new requests
  call `tizen.power.turnScreenOn()`.
* Polling is every 2 s (5 s timeout), decisions have a 5 s timeout, feedback
  flashes for 1 s, the countdown is 120 s. A 404/409 decision removes the
  request locally and moves on.
* `RELAY_URL` in `watch/js/config.js` must be the laptop's LAN IP on the watch,
  never `127.0.0.1` or `localhost` (those mean the watch itself). The shipped
  loopback URL is only for desktop testing.
* `watch/icon.png` is generated by `python3 scripts/make_icon.py` and is needed
  before `tizen build-web`/`tizen package`.

## Configuration and secrets

The committed `config.json` and `watch/js/config.js` both contain the
placeholder `CHANGE-ME-long-random-string`. For any real deployment:

1. Generate a token with
   `python3 -c "import secrets;print(secrets.token_urlsafe(32))"`.
2. Put it in both files and restart the relay (the hook reads config on every
   invocation; the relay reads it only at startup).
3. Set `RELAY_URL` in `watch/js/config.js` to `http://<laptop-LAN-IP>:8787`.
4. Rebuild, package and reinstall the watch app after editing `config.js`.

Do not commit a real token or a LAN-specific config. The token is embedded in
the `.wgt` and can be extracted from it. Plain HTTP is only appropriate on a
trusted home network; for remote use put the relay behind HTTPS (e.g. a
Cloudflare Tunnel) and use a long token. CORS is `*` and is not authentication.
See README section 6 for the full security note.

## Local smoke test

From `watch-approve/`:

```bash
python3 scripts/make_icon.py
python3 relay/relay_server.py             # terminal 1
curl -sS http://127.0.0.1:8787/health     # terminal 2
open watch/index.html                     # or xdg-open; desktop preview
./scripts/fake_request.sh                 # approve/deny in the browser
./scripts/test_hook.sh                    # test real hook stdout and exit code
```

`test_hook.sh` waits up to `hook_wait_seconds`; answer on the watch/browser to
see allow/deny JSON, or let it time out to see the empty-stdout fail-safe path.
The relay logs each request to stdout. On macOS `caffeinate -i` can keep the
laptop awake during long tests.

## Remaining work

### Required before calling it shipped

1. **Real watch validation.** Follow README section 4 (Tizen Studio + Web CLI,
   Samsung Certificate Extension, developer mode, Debugging + Wi-Fi,
   `sdb connect <watch-ip>:26101`, Samsung certificate profile including the
   watch DUID, `tizen build-web -- .`,
   `tizen package -t wgt -s <profile> -- .buildResult`,
   `tizen install -n <file>.wgt -t <serial>`). Confirm:
   * the `.wgt` installs and launches from the app list;
   * idle state shows a green dot / "Relay connected";
   * an incoming request vibrates and wakes/turns on the screen;
   * Approve and Deny both produce the exact hook JSON;
   * timeout produces empty stdout and exit 0;
   * two queued requests show "1 of 2" and advance correctly;
   * the screen-off/background behavior on this firmware (see README 5.3);
   * relay stopped, wrong token and wrong LAN IP produce a safe fallback;
   * rotary bezel scrolls the summary and the back key exits the app.
2. **Live Claude Code validation.** Register the hook in
   `~/.claude/settings.json` with an absolute path and `timeout: 90`, restart
   Claude Code, and exercise real permission prompts. Record the Claude Code
   version and any event-shape differences in this file or README.
3. **Update docs** with whatever real-device testing reveals (especially exact
   Tizen Studio/CLI paths and install error text on the target firmware).

### Known limitations / intentional trade-offs

* In-memory relay: a restart loses pending requests; the hook then falls back
  safely. No persistence, database, rate limiting, audit log or multi-user
  pairing. One shared token protects the whole relay.
* `/health` is unauthenticated by design; it returns only `{"ok":true}`.
* The watch app has its relay URL and token compiled in; changing either needs
  a rebuild/reinstall. There is no settings screen or QR pairing flow.
* The hook stops waiting on the first status-poll network error rather than
  retrying; this favors fast fail-safe behavior over resilience to a blip.
* Tizen power management may still suspend the web runtime when the screen is
  off on some firmware; `background-support="enable"`, `visibilitychange`
  repolling and `tizen.power.turnScreenOn()` mitigate but cannot guarantee
  delivery. The laptop must also stay awake with the relay running.
* The desktop preview is only a preview; it does not reproduce Tizen
  vibration, screen wake, rotary events, the back key, or background rules.
* `config.json` is read by both the hook and relay. The relay validates its own
  fields; the hook validates only the fields it uses.

### Possible follow-ups (not required)

* Commit a permanent test suite (Python flow/API tests and a browser test) so
  regressions are easy to catch.
* Add a small `config` UI or a build-time substitution flow for the watch URL
  and token so a rebuild is not needed for every change.
* Persist relay state (or at least make expiry/late-decision behavior
  configurable) if the team wants requests to survive relay restarts.
* Add per-device pairing or short-lived tokens if the relay ever leaves a
  trusted LAN.
