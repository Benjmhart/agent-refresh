#!/usr/bin/env bash
# tests/live.sh: one real refresh, end to end, in a throwaway herdr (herdr-sandbox). A Haiku agent with a tiny task and
# a HANDOFF.md in its folder ($AR_LIVE_DIR, default ~/.cache/ar-live); AGENT_REFRESH_THRESHOLD=99 so it qualifies at
# once; passes see only that folder's processes (AGENT_UPGRADE_ONLY_CWD). Checks: a busy agent is not asked; an idle
# one is asked; it answers CONTEXT-READY; the next pass types /clear (new session id) and the continue prompt; the
# agent resumes from the handoff; with AR_LIVE_LOOP=1 the agent runs under /loop 30m and its loop must come back after
# /clear. Prints PASS/FAIL per check, exits 1 on any FAIL. About 2-4 minutes.
# Never `pkill -f`: processes are found by their cwd.
set -uo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
[[ -n ${HERDR_SANDBOX:-} ]] || exec herdr-sandbox bash "$ROOT/tests/live.sh" "$@"
D=${AR_LIVE_DIR:-$HOME/.cache/ar-live}
C=$D/c1
CL=$HOME/.local/bin/claude
FAILS=0
LOOP=${AR_LIVE_LOOP:+/loop 30m }
mkdir -p "$C"; rm -rf "$D/state" "$D/austate" "$C"/*
[[ -d $D/.git ]] || git -C "$D" init -q
cat >"$C/HANDOFF.md" <<'EOF'
# HANDOFF
Task: a test of agent-refresh. Next step: reply with one line: resumed from handoff
EOF

cleanup() {
  for p in /proc/[0-9]*; do
    [[ $(readlink "$p/cwd" 2>/dev/null) == "$D"* ]] && kill "${p#/proc/}" 2>/dev/null
  done
}
trap cleanup EXIT
export AGENT_UPGRADE_ONLY_CWD=$C AGENT_REFRESH_STATE=$D/state AGENT_UPGRADE_STATE=$D/austate AGENT_UPGRADE_TELL= \
       AGENT_REFRESH_THRESHOLD=99 PYTHONPATH=$ROOT
ar() { python3 -c "import agent_refresh as r, agent_upgrade as a; r.prepare(); print($*)" 2>/dev/null; }
pass_() { OUT=$(python3 "$ROOT/agent_refresh.py" once 2>&1); sed 's/^/    | /' <<<"$OUT"; }
waitfor() { local end=$((SECONDS + $1)) what=$2; shift 2
  until "$@"; do (( SECONDS < end )) || { echo "    timed out: $what"; return 1; }; sleep 2; done; }
check() { local n=$1; shift; if "$@"; then echo "PASS $n"; else echo "FAIL $n"; FAILS=$((FAILS + 1)); fi; }
on_screen() { herdr pane read "$1" | grep -qF -- "$2"; }
idle() { [[ $(ar "a.status('$P')") =~ ^(idle|done)$ ]]; }
sid() { ar "a.sess(a.claude_pid('$P'), 'sessionId')"; }
said() { grep -qF -- "$1" "$(ar "a.transcript('$(sid)')")" 2>/dev/null; }
ready() { [[ -n $(ar "r.ready_path(open(a.transcript('$(sid)')))") ]]; }
working() { [[ $(ar "a.status('$P')") == working ]]; }
replied() { ar "any('$1' in (b.get('text') or '').lower() for l in open(a.transcript('$(sid)')) for m in [__import__('json').loads(l).get('message') or {}] if isinstance(m, dict) and m.get('role') == 'assistant' and isinstance(m.get('content'), list) for b in m['content'] if isinstance(b, dict))" | grep -q True; }

herdr server >/dev/null 2>&1 &
waitfor 20 "sandbox herdr server" herdr pane list >/dev/null 2>&1 || exit 1
newpane() { herdr workspace create --cwd "$1" | python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["root_pane"]["pane_id"])'; }
trusted() { python3 -c 'import json,os,sys; d=json.load(open(os.path.expanduser("~/.claude.json")))
sys.exit(0 if d.get("projects",{}).get(sys.argv[1],{}).get("hasTrustDialogAccepted") else 1)' "$D"; }
if ! trusted; then
  p=$(newpane "$D"); sleep 1; herdr pane send-text "$p" "$CL"; herdr pane send-keys "$p" enter
  waitfor 60 "trust dialog" on_screen "$p" "trust this folder" && { herdr pane send-keys "$p" down; herdr pane send-keys "$p" enter; }
  waitfor 30 "trust recorded" trusted || exit 1
  herdr pane send-keys "$p" c-c; herdr pane send-keys "$p" c-c
fi

P=$(newpane "$C"); sleep 1
herdr pane send-text "$P" "$CL --allowedTools Bash --permission-mode acceptEdits --model haiku '${LOOP}Test, follow exactly. Run python3 -c \"import time; time.sleep(25)\" with the Bash tool (not in the background), then reply only: ok. Later prompts from [agent-refresh]: append a line saying \"checkpoint\" to HANDOFF.md in this folder, do not commit, and reply with the CONTEXT-READY line asked for, naming HANDOFF.md.'"
herdr pane send-keys "$P" enter
has_sid() { [[ -n $(sid) ]]; }
waitfor 60 "agent up" has_sid
waitfor 30 "agent working" working
pass_
check "busy agent is not asked" bash -c "! grep -q '^asked' <<<\"\$0\"" "$OUT"
waitfor 90 "first turn done" idle
S1=$(sid)
pass_
check "idle agent below threshold is asked" grep -q "^asked $P" <<<"$OUT"
waitfor 120 "CONTEXT-READY" ready && waitfor 60 "idle after READY" idle
check "agent replied CONTEXT-READY" ready
check "handoff updated" grep -q checkpoint "$C/HANDOFF.md"
pass_
check "pass refreshed it" grep -q "^refreshed $P" <<<"$OUT"
S2=$(sid)
check "/clear took (new session id)" test -n "$S2" -a "$S2" != "$S1"
check "continue prompt submitted" said "Continue from your handoff: "
waitfor 120 "resumed" replied "resumed from handoff"
check "agent resumed from its handoff" replied "resumed from handoff"
if [[ -n $LOOP ]]; then
  pass_   # an interval /loop is a cron job /clear keeps: nothing is retyped
  check "its /loop was not typed again" bash -c "! grep -q 'relaunched' <<<\"\$0\"" "$OUT"
  waitfor 60 "idle" idle
  ar "a.say('$P', 'Use the CronList tool, then reply only: JOBS=<how many jobs it lists>')"
  waitfor 90 "JOBS reply" replied "jobs="
  check "exactly one loop job after the refresh" replied "jobs=1"
fi
echo "$FAILS failed"
exit $((FAILS > 0))
