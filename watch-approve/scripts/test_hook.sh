#!/usr/bin/env bash
# Pipe a sample Claude Code PermissionRequest event into the hook and print
# exactly what it writes to stdout (plus its exit code).
#
# Start the relay first, then run this and approve/deny on the watch.
# If the relay is unreachable, or nobody answers within hook_wait_seconds,
# the hook prints nothing and exits 0 (Claude Code falls back to its prompt).

set -u

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
HOOK="$PROJECT_ROOT/hook/watch_hook.py"

if [ ! -f "$HOOK" ]; then
    echo "Missing hook script: $HOOK" >&2
    exit 1
fi

SAMPLE='{"session_id":"test-session","transcript_path":"/tmp/transcript.jsonl","cwd":"/home/me/proj","hook_event_name":"PermissionRequest","tool_name":"Bash","tool_input":{"command":"npm install foo","description":"Install foo"},"permission_mode":"default"}'

echo "Hook: $HOOK"
echo "Piping sample PermissionRequest JSON into stdin..."
echo "Waiting up to hook_wait_seconds (see config.json) for a watch decision..."
echo ""

OUTPUT="$(printf '%s\n' "$SAMPLE" | python3 "$HOOK")"
HOOK_STATUS=$?

echo "Exit code: $HOOK_STATUS"
echo "Hook stdout:"
if [ -n "$OUTPUT" ]; then
    printf '%s\n' "$OUTPUT"
else
    echo "(empty - fail-safe path; Claude Code shows its normal prompt)"
fi
