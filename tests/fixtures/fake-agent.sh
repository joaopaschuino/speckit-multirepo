#!/bin/sh
# Stand-in for an agent CLI (SPECKIT_INTEGRATION_CLAUDE_EXECUTABLE), shared by
# the e2e tests and scripts/dev/sandbox.py. Appends one record per call to
# $FAKE_AGENT_LOG, then reacts to sentinel files in the member repository:
#   fail-agent       exit 1
#   leave-open       do not check off the dispatched task file
#   fix-on-feedback  on a retry (feedback file among the args), create ./fixed
#   hang-agent       start a child that writes ./late-write after 4s, then hang
#   deny-agent       report a denied tool call as the devin CLI does, then hang
# Otherwise every "- [ ]" of the dispatched task file is checked off.
log="${FAKE_AGENT_LOG:?}"
{
  printf 'cwd=%s\n' "$(pwd)"
  printf 'args=%s\n' "$*"
  printf 'feature=%s\n' "${SPECIFY_FEATURE_DIRECTORY:-}"
  printf 'no_persist=%s\n' "${SPECIFY_FEATURE_NO_PERSIST:-}"
  printf -- '---\n'
} >> "$log"
case "$*" in *feedback.md*)
  if [ -f fix-on-feedback ]; then : > fixed; fi ;;
esac
if [ -f deny-agent ]; then
  echo 'warning: rejected a tool call that requires confirmation. Running in non-interactive mode.' >&2
  sleep 30
fi
if [ -f hang-agent ]; then
  ( sleep 4; : > late-write ) &
  sleep 30
fi
if [ -f fail-agent ]; then
  exit 1
fi
tf=$(printf '%s' "$*" | grep -o 'tasks/[A-Za-z0-9_.-]*[.]md' | head -n 1)
f="${SPECIFY_FEATURE_DIRECTORY:-}/$tf"
if [ -n "$tf" ] && [ -f "$f" ] && [ ! -f leave-open ]; then
  sed 's/^\([[:space:]]*[-*][[:space:]]*\)\[ \]/\1[X]/' "$f" > "$f.tmp" && mv "$f.tmp" "$f"
fi
exit 0
