"""agent-refresh: an agent low on context saves a handoff, gets /clear, and carries on from that handoff.

Each pass looks at every Claude Code session in a herdr (or tmux) pane. One below the threshold (default 60% context
left) is asked, when idle with an empty box, to update its handoff and reply CONTEXT-READY: <path>. A later pass that
finds that reply, the agent idle, types /clear, checks it took (a new session id), then submits "Continue from your
handoff: <path>" and retypes a self-paced /loop (an interval /loop is a cron job /clear keeps). Nothing is ever interrupted, killed or typed over a draft;
an agent that does not answer within a few idle passes is left alone and asked again after 1, 2, 4, 8 hours.

  agent_refresh.py once [--dry-run]   one pass (one at a time, by flock)
  agent_refresh.py status             each session's context left and where it stands
  agent_refresh.py setup systemd      write a user timer (a pass every 10 min); enable it yourself

Environment: AGENT_REFRESH_THRESHOLD (percent left, default 60), AGENT_REFRESH_STATE (default
~/.local/state/agent-refresh), AGENT_REFRESH_WINDOW (context window in tokens when no status-line record exists,
default 200000), AGENT_REFRESH_ASK (the ask's text; {left} becomes the percent left; it must ask for the
CONTEXT-READY: <path> reply), AGENT_UPGRADE_PATH (agent-upgrade's checkout, used as a library). Standard library
only; Linux.
"""
import glob, json, os, re, shlex, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
for d in (os.environ.get("AGENT_UPGRADE_PATH"), os.path.expanduser("~/.local/share/agent-upgrade"),
          os.path.join(os.path.dirname(HERE), "agent-upgrade")):
    if d and os.path.exists(os.path.join(d, "agent_upgrade.py")):
        sys.path.insert(0, d)
        break
try:
    import agent_upgrade as au   # discovery, status, screen reading, typing, loop memory
except ImportError:
    sys.exit("agent-refresh needs agent-upgrade (https://github.com/Benjmhart/agent-upgrade): clone it beside this "
             "checkout or into ~/.local/share/agent-upgrade, or set $AGENT_UPGRADE_PATH to its folder")

THRESHOLD = float(os.environ.get("AGENT_REFRESH_THRESHOLD") or 60)
WINDOW = int(os.environ.get("AGENT_REFRESH_WINDOW") or 200000)
STATE = os.environ.get("AGENT_REFRESH_STATE") or os.path.join(
    os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "agent-refresh")
CTX = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "claude-ctx")
GIVE_UP = 3   # idle passes after the ask with no CONTEXT-READY: left alone, then backed off
TAG = "[agent-refresh]"
ASK = TAG + " " + (os.environ.get("AGENT_REFRESH_ASK") or
                   "Your context is at {left}% left. Start nothing new: write a short handoff of where you are (a "
                   "HANDOFF.md, or your project's usual place: where the work stands, next steps), then reply exactly "
                   "CONTEXT-READY: <path to the handoff>")
CONTINUE = "Continue from your handoff: %s. Read it first, then carry on with the next step."


def context_left(sid, now=None):
    """Percent of the context window left, or None. The status line's record (~/.local/state/claude-ctx/<sid>: one
    number, the percent left; README shows a status line that writes it) when there is one: it knows the model's real
    window. Else the transcript's last main-thread usage over AGENT_REFRESH_WINDOW."""
    try:
        return float(open(os.path.join(CTX, sid)).read().strip())
    except (OSError, ValueError):
        pass
    f = au.transcript(sid)
    if not f:
        return None
    with open(f, encoding="utf-8", errors="replace") as fh:
        return left_from_lines(fh, WINDOW)


def left_from_lines(lines, window):
    used = None
    for ln in lines:
        if '"usage"' not in ln:
            continue
        try:
            d = json.loads(ln)
            u = d["message"]["usage"]
        except (ValueError, KeyError, TypeError):
            continue
        if not d.get("isSidechain") and isinstance(u, dict):
            used = sum(u.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
                       ) or used   # an API error's message says 0: not an empty context
    return None if used is None else max(0.0, 100.0 * (1 - used / window))


def ready_path(lines):
    """The <path> of the last CONTEXT-READY: line the agent wrote after the last agent-refresh ask, or ""; and whether a
    person or another agent wrote to it after that line (the handoff may not know of it): (path, late)."""
    path, late = "", False
    for ln in lines:
        try:
            d = json.loads(ln)
            m = d.get("message") or {}
        except (ValueError, AttributeError):
            continue
        c = m.get("content") if isinstance(m, dict) else None
        c = [{"type": "text", "text": c}] if isinstance(c, str) else c if isinstance(c, list) else []
        texts = [b.get("text") or "" for b in c if isinstance(b, dict) and b.get("type") == "text"]
        if m.get("role") == "user" and any(t.startswith(TAG) for t in texts):
            path, late = "", False
        elif m.get("role") == "user" and path and texts and isinstance(d.get("origin"), dict) \
                and d["origin"].get("kind") in ("human", "peer"):   # not a loop's prompt or a task notification
            late = True
        elif m.get("role") == "assistant":
            for t in texts:
                r = re.findall(r"^\W*CONTEXT-READY:\s*(.+?)\s*$", t, re.M)
                if r:
                    late = False
                    path = r[-1].strip("`*\"' ")
                    path = re.split(r"\s+[(—–-]", path)[0].strip("`*\"' ")  # drop a trailing note
    return path, late


def load(sid):
    try:
        return json.load(open(os.path.join(STATE, sid + ".json")))
    except (OSError, ValueError):
        return {}


def save(sid, st):
    json.dump(st, open(os.path.join(STATE, sid + ".json"), "w"))


def held(st, now):
    """Why a backed-off session waits ("3 times; next ask 12:40"), or "". Waits 1, 2, 4, 8 h after each give-up."""
    n = st.get("n", 0)
    nxt = st.get("at", 0) + 3600 * 2 ** min(n - 1, 3)
    if st.get("stage") != "held" or now >= nxt:
        return ""
    return f"no answer {n} time{'s' * (n > 1)}; next ask {time.strftime('%H:%M', time.localtime(nxt))}"


def step(st, left, idle, typable, path, now):
    """The state machine, pure: (action, new state). Actions: "" (nothing), "ask", "refresh", "give-up".
    Stages: none -> asked -> (refresh: done) | (give-up: held -> asked again once the backoff ends)."""
    stage = st.get("stage")
    if stage == "done":
        return "", st
    if stage == "asked":
        if path:
            return ("refresh", st) if idle and typable else ("", st)
        if not idle:
            return "", st   # its turn (the handoff, or work it was doing) is not over: wait
        st = dict(st, idle=st.get("idle", 0) + 1)
        if st["idle"] >= GIVE_UP:
            return "give-up", {"stage": "held", "n": st.get("n", 0) + 1, "at": now}
        return "", st
    if left is None or left >= THRESHOLD or held(st, now) or not (idle and typable):
        return "", st
    return "ask", {"stage": "asked", "at": now, "idle": 0, "n": st.get("n", 0), "left": round(left)}


def sessions():
    """[(pane, pid, sid)]: each pane's own claude (not a daemon viewer), never the one running this pass."""
    mine, out = au.ancestors(), []
    for p in au.pids():
        if not au.exe(p).startswith(au.VDIR + "/") or au.comm(au.ppid(p)) not in au.SHELLS or int(p) in mine:
            continue
        pane, sid = au.pane_of(p), au.sess(p, "sessionId")
        if pane and sid and not au.viewing(p):
            out.append((pane, p, sid))
    return out


def own_clear(pane):
    """The box holds only the /clear an earlier pass typed (with its greyed "[name]" hint or not): not a draft."""
    return bool(re.fullmatch(r"/clear(\s+\[\w+\])?", " ".join(au.box(pane))))


def clear(pane, pid, sid):
    """Type /clear and confirm it took: the session gets a new id. (ok, why not). A key press can be lost (a loaded
    machine, 2026-12-25: five /clear sat unsent for hours, each then a "draft" to every pass), so while the box still
    holds only /clear it is pressed again. Looked at every second: the text can be drawn late too, and looks only at
    set times missed it (likely 2026-12-27: left there until the next pass). A failure says what was seen."""
    if not own_clear(pane):   # else an earlier pass left it there: submit that one
        why = au.untypable(pane)
        if why:
            return False, why
        au.send_text(pane, "/clear")
        time.sleep(1)
    last, presses = -9, 0
    for i in range(25):
        if au.sess(pid, "sessionId") not in ("", sid):
            return True, ""
        # the 1st press accepts the menu's entry, the 2nd submits; then every 3 s, for what is left
        if i - last >= (1 if presses < 2 else 3) and own_clear(pane):
            sel = au.menu_sel(au.screen(pane))
            if sel and sel != "/clear":
                au.key(pane, "c-c")
                return False, f"menu highlighted {sel}, not /clear"
            au.key(pane, au.U["accept"] if sel else au.U["submit"])
            last, presses = i, presses + 1
        time.sleep(1)
    return False, (f"typed /clear but the session id did not change ({presses} presses; box {' '.join(au.box(pane))[:40]!r}, "
                   f"menu {au.menu_sel(au.screen(pane)) or 'closed'}, {au.status(pane) or 'unknown state'}); look at the pane")


def loop_line(pid, sid):
    """The /loop the session runs, from agent-upgrade's loop memory (its transcript, else the hooks' record)."""
    ls = au.loop_state(sid)
    line = ls.split(" ", 1)[1] if ls.startswith("active /loop") else ""
    return line or au.record(pid).get("loop") or ""


def scheduled(loop):
    """A /loop with an interval ("/loop 30m ...", or "/loop ... every 20 minutes" at its end) is a session cron job, which /clear keeps: typing it again would run
    it twice (CronList showed 2 jobs). A self-paced one (no interval) is retyped."""
    return bool(re.match(r"/loop\s+\d+[smhd](\s|$)", loop) or re.search(
        r"\severy\s+\d+\s*(s|secs?|seconds?|m|mins?|minutes?|h|hrs?|hours?|d|days?)\s*$", loop, re.I))


def refresh(pane, pid, sid, path):
    loop = loop_line(pid, sid)
    ok, why = clear(pane, pid, sid)
    if not ok:
        return False, why
    save(sid, dict(load(sid), stage="done"))   # resumed later (claude --resume), it is not cleared again
    new = au.sess(pid, "sessionId")
    note = f"its loop keeps running: {loop}" if loop and scheduled(loop) else f"its loop comes back: {loop}" if loop else ""
    if loop and not scheduled(loop):   # agent-upgrade's relaunch() types it once the agent is idle again
        open(os.path.join(au.CR_STATE, "relaunch-" + new), "w").write(loop + "\n")
    for _ in range(10):
        if au.status(pane) in ("idle", "done") and not au.box(pane):
            break
        time.sleep(1)
    ok, why = au.say(pane, CONTINUE % path)
    return (True, note) if ok else (False, f"cleared, but the continue prompt did not go in ({why}); type it: " +
                                    CONTINUE % path)


def handoff_exists(pid, path):
    return os.path.exists(os.path.join(au.cwd(pid), os.path.expanduser(path)))


def unit_env(k, v):
    """An Environment= line: systemd expands % and \\ even inside quotes (AGENT_REFRESH_ASK's "{left}%")."""
    return f"Environment={k}=" + shlex.quote(v.replace("\\", "\\\\").replace("%", "%%").replace("\n", "\\n")) + "\n"


def setup_systemd(write=True):
    """The user timer and service, {path: content}; written unless write=False (to compare first and rerun setup only on a change)."""
    d = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "systemd/user")
    env = {k: os.environ[k] for k in ("PATH", "AGENT_REFRESH_THRESHOLD", "AGENT_REFRESH_STATE", "AGENT_REFRESH_WINDOW",
                                      "AGENT_REFRESH_ASK", "AGENT_UPGRADE_PATH", "HERDR_SOCKET_PATH") if os.environ.get(k)}
    files = {
        os.path.join(d, "agent-refresh.service"): "[Unit]\nDescription=agent-refresh: clear and resume agents low on context\n\n"
        "[Service]\nType=oneshot\n" + "".join(unit_env(k, v) for k, v in env.items())
        + f"ExecStart={sys.executable} {os.path.abspath(__file__)} once\n",
        os.path.join(d, "agent-refresh.timer"): "[Unit]\nDescription=agent-refresh every 10 minutes\n\n[Timer]\nOnBootSec=3min\n"
        "OnCalendar=*:5/10\n\n[Install]\nWantedBy=timers.target\n",   # :05, :15..: between agent-upgrade's passes
    }
    if not write:
        return files
    os.makedirs(d, exist_ok=True)
    for path, c in files.items():
        open(path, "w").write(c)
        print(f"wrote {path}")
    print("enable with: systemctl --user daemon-reload && systemctl --user enable --now agent-refresh.timer")
    return files


def prepare():
    try:
        au.U["cur"] = os.path.realpath(os.path.expanduser("~/.local/bin/claude"), strict=True)
    except OSError:
        pass
    try:
        au.U["accept"], au.U["submit"] = au.keybindings(json.load(open(f"{au.CLAUDE}/keybindings.json")))
    except (OSError, ValueError):
        pass
    os.makedirs(STATE, exist_ok=True)
    os.makedirs(au.CR_STATE, exist_ok=True)


def status_cmd():
    prepare()
    for pane, pid, sid in sessions():
        left, st = context_left(sid), load(sid)
        print(f"{pane}\t{au.ws_name(pane) or '-'}\t{'?' if left is None else f'{left:.0f}%'} left\t"
              f"{st.get('stage') or ('below threshold' if left is not None and left < THRESHOLD else 'ok')}"
              f"\t{held(st, time.time())}")


def once(dry):
    import fcntl
    prepare()
    au.U["dry"] = dry
    lock = open(os.path.join(STATE, "pass.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("another pass is running: skipped")
        return 0
    now, failed = time.time(), 0
    for f in glob.glob(os.path.join(STATE, "*.json")):   # sessions long gone
        if now - os.path.getmtime(f) > 7 * 86400:
            os.remove(f)
    for pane, pid, sid in sessions():
        st, left = load(sid), context_left(sid)
        if st.get("stage") is None and (left is None or left >= THRESHOLD):
            continue
        s = au.status(pane)
        idle = s in ("idle", "done")
        why = au.untypable(pane) if idle else s or "unknown state"
        if os.path.exists(os.path.join(au.CR_STATE, f"ask-{pid}")):
            why = "agent-upgrade asked it to wind down"
        t = au.transcript(sid)
        path = ""
        if st.get("stage") == "asked" and t:
            with open(t, encoding="utf-8", errors="replace") as fh:
                path, late = ready_path(fh)
            if late and not own_clear(pane):   # written to since its CONTEXT-READY: the ask starts over
                st, path = {"n": st.get("n", 0)}, ""
            if path and not handoff_exists(pid, path):
                print(f"note {pane}: CONTEXT-READY names {path}, which does not exist; not cleared")
                path = ""
        if path and idle and why and own_clear(pane):
            why = ""   # an earlier pass's /clear, typed and never sent: clear() submits it
        act, new = step(st, left, idle, not why, path, now)
        lt = "?" if left is None else f"{left:.0f}%"
        if dry:
            print(f"{pane}: {lt} left, {st.get('stage') or 'not asked'}" + (f", would {act}" if act else f" ({why or 'waiting'})"))
            continue
        if act == "ask":
            ok, r = au.say(pane, ASK.replace("{left}", str(new["left"])))
            if not ok:
                print(f"fail {pane}: could not ask ({r})")
                failed += 1
                continue
            print(f"asked {pane} ({lt} left) to save its handoff")
        elif act == "refresh":
            ok, r = refresh(pane, pid, sid, path)
            if not ok:
                print(f"fail {pane}: {r}")
                failed += 1
                continue   # stays asked: retried next pass
            print(f"refreshed {pane}: cleared, continuing from {path}" + (f"; {r}" if r else ""))
        elif act == "give-up":
            print(f"left alone {pane}: asked at {time.strftime('%H:%M', time.localtime(st['at']))}, no CONTEXT-READY "
                  f"in {GIVE_UP} idle passes; {held(new, now)}")
        elif st.get("stage") or why:
            print(f"skip {pane}: {lt} left, {held(st, now) or st.get('stage') or why}")
        if new != st:
            save(sid, new)
    au.relaunch()   # loops waiting to come back after a refresh
    return 1 if failed else 0


def main(argv):
    if argv[:1] == ["once"] and argv[1:] in ([], ["--dry-run"]):
        sys.exit(once(argv[1:] == ["--dry-run"]))
    if argv == ["status"]:
        return status_cmd()
    if argv == ["setup", "systemd"]:
        return setup_systemd()
    sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
