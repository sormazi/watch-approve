#!/usr/bin/env bash
# Send a fake permission request to the relay with curl, then poll its status
# until the watch (or a manual curl) decides it or it expires.
#
# Usage:
#   ./scripts/fake_request.sh
#   ./scripts/fake_request.sh "Bash" "npm install left-pad --save" "/home/me/demo"
#
# Uses relay_url and token from ../config.json relative to this script.

set -u

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CONFIG="$PROJECT_ROOT/config.json"

if [ ! -f "$CONFIG" ]; then
    echo "Missing config file: $CONFIG" >&2
    exit 1
fi

RELAY_URL="$(python3 -c 'import json, sys
with open(sys.argv[1], encoding="utf-8") as fh:
    print(str(json.load(fh)["relay_url"]).rstrip("/"))
' "$CONFIG")" || {
    echo "Could not read relay_url from $CONFIG" >&2
    exit 1
}

TOKEN="$(python3 -c 'import json, sys
with open(sys.argv[1], encoding="utf-8") as fh:
    print(json.load(fh)["token"])
' "$CONFIG")" || {
    echo "Could not read token from $CONFIG" >&2
    exit 1
}

TOOL_NAME="${1:-Bash}"
SUMMARY="${2:-npm install left-pad --save}"
CWD="${3:-/home/me/demo-project}"

BODY="$(python3 -c 'import json, sys
print(json.dumps({
    "tool_name": sys.argv[1],
    "summary": sys.argv[2],
    "cwd": sys.argv[3],
    "session_id": "fake-session"
}))
' "$TOOL_NAME" "$SUMMARY" "$CWD")" || {
    echo "Could not build request JSON" >&2
    exit 1
}

echo "POST $RELAY_URL/requests  [tool: $TOOL_NAME]"
RESPONSE="$(curl -sS --max-time 5 -X POST "$RELAY_URL/requests" \
    -H "Content-Type: application/json" \
    -H "X-Token: $TOKEN" \
    --data-binary "$BODY")"
CURL_STATUS=$?
if [ "$CURL_STATUS" -ne 0 ]; then
    echo "Could not reach the relay at $RELAY_URL (curl exit $CURL_STATUS)." >&2
    echo "Is relay/relay_server.py running and is relay_url correct?" >&2
    exit 1
fi

ID="$(printf '%s' "$RESPONSE" | python3 -c 'import json, sys
try:
    data = json.load(sys.stdin)
    print(data.get("id", "") if isinstance(data, dict) else "")
except Exception:
    print("")
')"

if [ -z "$ID" ]; then
    echo "Relay did not return an id: $RESPONSE" >&2
    echo "Check that config.json and watch/js/config.js use the same token." >&2
    exit 1
fi

echo "Request id: $ID"
echo "Waiting for Approve/Deny on the watch (expires after 120 s)..."

POLL_URL="$RELAY_URL/requests/$ID"
DEADLINE=$(( $(date +%s) + 130 ))
LAST_STATUS=""

while :; do
    NOW=$(date +%s)
    if [ "$NOW" -ge "$DEADLINE" ]; then
        echo "Timed out waiting for the relay to expire the request." >&2
        exit 1
    fi

    POLL_RESPONSE="$(curl -sS --max-time 5 "$POLL_URL" -H "X-Token: $TOKEN" 2>/dev/null)"
    if [ $? -eq 0 ]; then
        STATUS="$(printf '%s' "$POLL_RESPONSE" | python3 -c 'import json, sys
try:
    data = json.load(sys.stdin)
    print(data.get("status", "") if isinstance(data, dict) else "")
except Exception:
    print("")
')"
        if [ -n "$STATUS" ] && [ "$STATUS" != "$LAST_STATUS" ]; then
            echo "$(date +%H:%M:%S) status: $STATUS"
            LAST_STATUS="$STATUS"
        fi
        if [ "$STATUS" = "allow" ]; then
            echo "Decision: ALLOW (the hook would print allow JSON now)"
            exit 0
        fi
        if [ "$STATUS" = "deny" ]; then
            echo "Decision: DENY (the hook would print deny JSON now)"
            exit 0
        fi
        if [ "$STATUS" = "expired" ]; then
            echo "Request expired without a decision."
            exit 1
        fi
    fi

    sleep 1
done
