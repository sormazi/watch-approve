#!/usr/bin/env python3
"""Claude Code PermissionRequest hook for Watch Approve.

The hook sends the pending permission request to the relay, waits for the
watch app's decision, and prints the matching Claude Code hook JSON. Any
failure, timeout, or missing decision prints nothing and exits 0, so Claude
Code falls back to its normal permission prompt.
"""

import json
import os
import sys
import time
import urllib.parse
import urllib.request

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(PROJECT_ROOT, "config.json")

ALLOW_OUTPUT = (
    '{"hookSpecificOutput":{"hookEventName":"PermissionRequest",'
    '"decision":{"behavior":"allow"}}}'
)
DENY_OUTPUT = (
    '{"hookSpecificOutput":{"hookEventName":"PermissionRequest",'
    '"decision":{"behavior":"deny","message":"Denied from watch"}}}'
)

MAX_RESPONSE_BYTES = 256 * 1024
REQUEST_TIMEOUT_SECONDS = 5.0
POLL_INTERVAL_SECONDS = 1.0


def debug(message):
    """Diagnostics go to stderr only; stdout is reserved for decision JSON."""
    try:
        print("watch_hook: %s" % message, file=sys.stderr, flush=True)
    except Exception:
        pass


def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as handle:
        config = json.load(handle)
    if not isinstance(config, dict):
        raise ValueError("config.json must contain a JSON object")

    relay_url = config.get("relay_url")
    if not isinstance(relay_url, str) or not relay_url.strip():
        raise ValueError("config.json: 'relay_url' must be a non-empty string")
    relay_url = relay_url.strip().rstrip("/")

    token = config.get("token")
    if not isinstance(token, str) or not token:
        raise ValueError("config.json: 'token' must be a non-empty string")

    wait_seconds = config.get("hook_wait_seconds", 75)
    if isinstance(wait_seconds, bool) or not isinstance(wait_seconds, (int, float)):
        raise ValueError("config.json: 'hook_wait_seconds' must be a number")
    wait_seconds = float(wait_seconds)
    if wait_seconds <= 0:
        raise ValueError("config.json: 'hook_wait_seconds' must be positive")

    return {
        "relay_url": relay_url,
        "token": token,
        "hook_wait_seconds": wait_seconds,
    }


def compact_json(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def fallback_summary(name, tool_input):
    return (name + " " + compact_json(tool_input))[:300]


def build_summary(tool_name, tool_input):
    name = tool_name if isinstance(tool_name, str) else str(tool_name)

    if not isinstance(tool_input, dict):
        return fallback_summary(name, tool_input)

    if name == "Bash":
        command = tool_input.get("command")
        if isinstance(command, str) and command.strip():
            return command
        return fallback_summary(name, tool_input)

    if name in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        file_path = tool_input.get("file_path")
        if not isinstance(file_path, str) or not file_path:
            # Real Claude Code NotebookEdit payloads use "notebook_path".
            if name == "NotebookEdit":
                file_path = tool_input.get("notebook_path")
        if isinstance(file_path, str) and file_path:
            label = "Write" if name == "Write" else "Edit"
            return "%s %s" % (label, file_path)
        return fallback_summary(name, tool_input)

    if name == "WebFetch":
        url = tool_input.get("url")
        if isinstance(url, str) and url:
            return url
        return fallback_summary(name, tool_input)

    return fallback_summary(name, tool_input)


def http_json(opener, url, token, method="GET", body=None, timeout=REQUEST_TIMEOUT_SECONDS):
    """Perform one JSON HTTP request and return (http_status, parsed_json)."""
    data = None
    headers = {"Accept": "application/json", "X-Token": token}
    if body is not None:
        data = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"

    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    with opener.open(request, timeout=timeout) as response:
        status = getattr(response, "status", None)
        if status is None:
            status = response.getcode()
        raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("relay response too large")
        text = raw.decode("utf-8")
        parsed = json.loads(text) if text.strip() else None
        return status, parsed


def submit_request(opener, config, tool_name, summary, cwd, session_id):
    payload = {
        "tool_name": tool_name,
        "summary": summary,
        "cwd": cwd,
        "session_id": session_id,
    }
    try:
        status, data = http_json(
            opener,
            config["relay_url"] + "/requests",
            config["token"],
            method="POST",
            body=payload,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        debug("relay POST failed (%s); no decision" % (exc,))
        return None

    if status != 201 or not isinstance(data, dict):
        debug("relay POST returned HTTP %s; no decision" % (status,))
        return None
    request_id = data.get("id")
    if not isinstance(request_id, str) or not request_id:
        debug("relay POST response had no id; no decision")
        return None
    return request_id


def wait_for_decision(opener, config, request_id, deadline):
    url = config["relay_url"] + "/requests/" + urllib.parse.quote(request_id, safe="")

    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            debug("timed out waiting for a decision")
            return None

        # Each status request is bounded both by the 5 s request timeout and by
        # the overall hook deadline, so the hook cannot overrun its wait time.
        timeout = max(0.05, min(REQUEST_TIMEOUT_SECONDS, remaining))
        try:
            status, data = http_json(
                opener,
                url,
                config["token"],
                method="GET",
                timeout=timeout,
            )
        except Exception as exc:
            debug("relay status poll failed (%s); no decision" % (exc,))
            return None

        if status != 200 or not isinstance(data, dict):
            debug("relay status poll returned HTTP %s; no decision" % (status,))
            return None

        request_status = data.get("status")
        if request_status == "allow":
            return "allow"
        if request_status == "deny":
            return "deny"
        if request_status == "expired":
            debug("request expired on the relay; no decision")
            return None
        if request_status != "pending":
            debug("unexpected relay status %r; no decision" % (request_status,))
            return None

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            debug("timed out waiting for a decision")
            return None
        time.sleep(min(POLL_INTERVAL_SECONDS, remaining))


def decide_from_stdin():
    """Process one hook invocation and return "allow", "deny", or None."""
    try:
        raw_input = sys.stdin.read()
    except Exception as exc:
        debug("could not read stdin (%s); no decision" % (exc,))
        return None

    if not raw_input or not raw_input.strip():
        debug("empty stdin; no decision")
        return None

    try:
        event = json.loads(raw_input)
    except Exception:
        debug("stdin was not valid JSON; no decision")
        return None
    if not isinstance(event, dict):
        debug("hook input was not a JSON object; no decision")
        return None

    tool_name = event.get("tool_name")
    if not isinstance(tool_name, str) or not tool_name:
        debug("hook input had no tool_name; no decision")
        return None

    tool_input = event.get("tool_input", {})
    cwd = event.get("cwd", "")
    if not isinstance(cwd, str):
        cwd = ""
    session_id = event.get("session_id", "")
    if not isinstance(session_id, str):
        session_id = ""

    summary = build_summary(tool_name, tool_input)

    try:
        config = load_config()
    except Exception as exc:
        debug("could not load config.json (%s); no decision" % (exc,))
        return None

    # An empty proxy map avoids environment proxies intercepting LAN traffic
    # and prevents the token from being forwarded to an unintended proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    started = time.monotonic()
    deadline = started + config["hook_wait_seconds"]
    request_id = submit_request(
        opener, config, tool_name, summary, cwd, session_id
    )
    if request_id is None:
        return None

    debug("request %s waiting for watch decision" % (request_id,))
    decision = wait_for_decision(opener, config, request_id, deadline)
    if decision in ("allow", "deny"):
        debug("decision for %s: %s" % (request_id, decision))
        return decision
    return None


def run():
    """Top-level entry point. Only ever writes a decision JSON to stdout."""
    decision = decide_from_stdin()
    if decision == "allow":
        sys.stdout.write(ALLOW_OUTPUT + "\n")
        sys.stdout.flush()
    elif decision == "deny":
        sys.stdout.write(DENY_OUTPUT + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    # Fail SAFE: any error, timeout, or unexpected exception means no stdout
    # and exit code 0, so Claude Code shows its own permission prompt.
    try:
        run()
    except BaseException as exc:
        debug("unexpected error (%s); no decision" % (exc,))
    sys.exit(0)
