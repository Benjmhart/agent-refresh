# agent-refresh

A coding agent low on context saves a handoff, gets a fresh context, and carries on from that handoff, without its
work being interrupted.

![Demo: an agent at 34% saves its handoff, replies CONTEXT-READY, is cleared and carries on from the handoff](docs/demo.gif)

(Made-up agents in a throwaway herdr; the two passes, 10 minutes apart, run by hand.)

Every 10 minutes a pass looks at each Claude Code session running in a herdr (or tmux) pane. One with less context left
than the threshold (60% by default) is asked, once it is idle with an empty input box:

> [agent-refresh] Your context is at N% left. Start nothing new: update your handoff now (the HANDOFF section of your
> task file, or HANDOFF.md: ...), commit it per your repo's rules, then reply exactly CONTEXT-READY: <path to the handoff>

A later pass that finds that reply, the agent idle again, types `/clear` (and checks the session got a new id), then
submits "Continue from your handoff: <path>. Read it first, then carry on with the next step." An interval `/loop`
(`/loop 30m ...`) keeps running: it is a session cron job, which `/clear` keeps. A self-paced `/loop` (no interval)
is typed again once the agent is idle.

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

Context left comes from the status line's record (`~/.local/state/claude-ctx/<session id>`, when a status line writes
one), else the transcript's last token usage over `AGENT_REFRESH_WINDOW` (default 200000).

Settings: `AGENT_REFRESH_THRESHOLD` (percent left, default 60), `AGENT_REFRESH_STATE` (default
`~/.local/state/agent-refresh`), `AGENT_REFRESH_WINDOW`, `AGENT_UPGRADE_PATH`.

## Needs

[agent-upgrade](https://github.com/benjmhart/agent-upgrade), used as a library (pane discovery, idle and draft checks,
typing, loop memory): found at `AGENT_UPGRADE_PATH`, else `~/.local/share/agent-upgrade`, else a sibling checkout
`../agent-upgrade`. Python 3 standard library, Linux (`/proc`).

## Tests

    python3 test_agent_refresh.py   # unit: context, the state machine, prompt texts
    bash tests/live.sh              # a real refresh of a Haiku agent in herdr-sandbox, 2-4 minutes

MIT licensed.

## More tools

- [herdr-queues](https://github.com/Benjmhart/herdr-queues): the sidebar and popup that sort every agent into what needs you now
- [herdr-inandout](https://github.com/Benjmhart/herdr-inandout): back and forward through the herdr workspaces you visited, like a browser
- [herdr-machine-icons](https://github.com/Benjmhart/herdr-machine-icons): one icon per pane for the machine it runs on
- [agent-upgrade](https://github.com/Benjmhart/agent-upgrade): restarts your Claude Code agents onto a new version without losing work
- [agent-decide](https://github.com/Benjmhart/agent-decide): every question your agents are waiting on, on every machine, answered from one screen
- [agent-next](https://github.com/Benjmhart/agent-next): what every agent means to do next, on one screen: start a job, message it or ask it
- [point-here](https://github.com/Benjmhart/point-here): Claude in Chrome points at what you must click, instead of describing it
- [browser-steering](https://github.com/Benjmhart/browser-steering): your agent drives a browser faster, more accurately and on far fewer tokens
