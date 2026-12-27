# agent-refresh

A coding agent low on context saves a handoff, gets a fresh context, and carries on from that handoff, without its
work being interrupted.

![Demo: an agent at 34% saves its handoff, replies CONTEXT-READY, is cleared and carries on from the handoff](docs/demo.gif)

(Made-up agents in a throwaway herdr; the two passes, 10 minutes apart, run by hand.)

**Where it works.** agent-refresh drives the Claude Code CLI in a terminal pane under herdr or tmux, on Linux: it
types `/clear` and the line to carry on into that pane. The chat panels of the VS Code extension and the desktop app
can't be driven, because nothing outside them can submit a prompt there. In VS Code, run `claude` inside tmux in the
integrated terminal (`tmux`, then `claude`): the pass finds the session from its own `TMUX` variable, whatever tmux
socket it uses, and under tmux it needs [agent-upgrade](https://github.com/Benjmhart/agent-upgrade)'s plugin hooks
to know when the session is idle.

Every 10 minutes a pass looks at each Claude Code session running in a herdr (or tmux) pane. One with less context left
than the threshold (60% by default) is asked, once it is idle with an empty input box:

> [agent-refresh] Your context is at N% left. Start nothing new: write a short handoff of where you are (a HANDOFF.md,
> or your project's usual place: ...), then reply exactly CONTEXT-READY: <path to the handoff>

`AGENT_REFRESH_ASK` replaces that text (after the `[agent-refresh]` tag): `{left}` in it becomes the percent left, and
it must still ask for the `CONTEXT-READY: <path>` reply.

A later pass that finds that reply, the agent idle again, types `/clear` (and checks the session got a new id), then
submits "Continue from your handoff: <path>. Read it first, then carry on with the next step." An interval `/loop`
(`/loop 30m ...`, `/loop ... every 20m`) keeps running: it is a session cron job, which `/clear` keeps. A self-paced `/loop` (no interval)
is typed again once the agent is idle. If you or another agent wrote to it after its `CONTEXT-READY`, the handoff may
not cover that: it is asked for a new one instead. A cleared session you resume later is not cleared again.

It never interrupts a turn, kills anything, or types over a draft; a session showing a question, Claude's agent view,
or being wound down by agent-upgrade is left until next pass. One that does not answer within 3 idle passes is left
alone (reported in the log) and asked again after 1, 2, 4, then 8 hours.

## Use

    python3 agent_refresh.py once [--dry-run]   # one pass
    python3 agent_refresh.py status             # each session's context left and stage
    python3 agent_refresh.py setup systemd      # writes ~/.config/systemd/user/agent-refresh.{service,timer}
    systemctl --user daemon-reload && systemctl --user enable --now agent-refresh.timer

From a script, `agent_refresh.setup_systemd(write=False)` returns `{path: content}` without writing, to rerun setup
only when a file differs.

Context left comes from the status line's record when there is one: `~/.local/state/claude-ctx/<session id>`, a file
holding one number, the percent of context left. Else it is the transcript's last token usage over
`AGENT_REFRESH_WINDOW` (default 200000); with a 1M-context model set `AGENT_REFRESH_WINDOW=1000000`, or every session
looks nearly full. A status line command that writes the record (Claude Code pipes it JSON with `session_id` and
`context_window.remaining_percentage`), in `~/.claude/statusline.py`:

```python
import json, os, sys
d = json.load(sys.stdin)
left = (d.get("context_window") or {}).get("remaining_percentage")
if left is not None:
    p = os.path.expanduser("~/.local/state/claude-ctx")
    os.makedirs(p, exist_ok=True)
    open(os.path.join(p, d["session_id"]), "w").write(f"{left}\n")
    print(f"{left:.0f}% context left")
```

and in `~/.claude/settings.json`: `"statusLine": {"type": "command", "command": "python3 ~/.claude/statusline.py"}`.

Settings: `AGENT_REFRESH_THRESHOLD` (percent left, default 60), `AGENT_REFRESH_STATE` (default
`~/.local/state/agent-refresh`), `AGENT_REFRESH_WINDOW`, `AGENT_REFRESH_ASK`, `AGENT_UPGRADE_PATH`.

## Needs

[agent-upgrade](https://github.com/Benjmhart/agent-upgrade), used as a library (pane discovery, idle and draft checks,
typing, loop memory): found at `AGENT_UPGRADE_PATH`, else `~/.local/share/agent-upgrade`, else a sibling checkout
`../agent-upgrade`. Python 3 standard library, Linux (`/proc`).

## Tests

    python3 test_agent_refresh.py   # unit: context, the state machine, prompt texts
    bash tests/live.sh              # a real refresh of a Haiku agent in a throwaway herdr server, 2-4 minutes

MIT licensed.

Related: [agent-upgrade](https://github.com/Benjmhart/agent-upgrade), [herdr-queues](https://github.com/Benjmhart/herdr-queues),
[agent-decide](https://github.com/Benjmhart/agent-decide), [agent-next](https://github.com/Benjmhart/agent-next).
