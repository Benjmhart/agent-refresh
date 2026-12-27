"""Stdlib tests: context computation, the state machine, prompt texts, the CONTEXT-READY reply. python3 test_agent_refresh.py
Needs agent-upgrade (AGENT_UPGRADE_PATH, ~/.local/share/agent-upgrade or a sibling checkout): CI checks it out."""
import contextlib, io, json, os, shutil, subprocess, sys, tempfile, time, unittest
from unittest import mock

os.environ["AGENT_REFRESH_THRESHOLD"] = "60"
os.environ["XDG_STATE_HOME"] = tempfile.mkdtemp()
import agent_refresh as r


def msg(role, text, **kw):
    return json.dumps({"message": {"role": role, "content": [{"type": "text", "text": text}]}, **kw})


def usage(tokens, side=False):
    return json.dumps({"isSidechain": side, "message": {"role": "assistant", "usage": {
        "input_tokens": 2, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": tokens - 1002}}})


class Context(unittest.TestCase):
    def test_last_main_thread_usage(self):
        lines = [usage(50000), usage(120000), usage(190000, side=True)]
        self.assertAlmostEqual(r.left_from_lines(lines, 200000), 40.0)

    def test_an_api_errors_zero_usage_is_ignored(self):
        zero = json.dumps({"message": {"role": "assistant", "model": "<synthetic>", "usage": {"input_tokens": 0}}})
        self.assertAlmostEqual(r.left_from_lines([usage(120000), zero], 200000), 40.0)

    def test_none_without_usage(self):
        self.assertIsNone(r.left_from_lines([msg("user", "hi")], 200000))

    def test_status_line_record_wins(self):
        os.makedirs(r.CTX, exist_ok=True)
        open(os.path.join(r.CTX, "s1"), "w").write("42.5\n")
        self.assertEqual(r.context_left("s1"), 42.5)
        self.assertIsNone(r.context_left("no-such-session"))


class Ready(unittest.TestCase):
    ask = r.ASK.replace("{left}", "55")

    def path(self, lines):
        return r.ready_path(lines)[0]

    def test_after_the_ask(self):
        self.assertEqual(self.path([msg("user", self.ask), msg("assistant", "Done.\nCONTEXT-READY: `HANDOFF.md`")]),
                         "HANDOFF.md")

    def test_an_answer_before_a_new_ask_does_not_count(self):
        self.assertEqual(self.path([msg("user", self.ask), msg("assistant", "CONTEXT-READY: a.md"),
                                       msg("user", self.ask)]), "")

    def test_written_to_after_its_answer(self):
        done = [msg("user", self.ask, origin={"kind": "human"}), msg("assistant", "CONTEXT-READY: a.md")]
        for kind, want in (("human", True), ("peer", True), ("task-notification", False)):
            self.assertEqual(r.ready_path(done + [msg("user", "also do X", origin={"kind": kind})]), ("a.md", want))
        self.assertEqual(r.ready_path(done + [msg("user", "a loop's prompt", isMeta=True)]), ("a.md", False))
        self.assertEqual(r.ready_path(done + [msg("user", "X", origin={"kind": "human"}),
                                              msg("assistant", "CONTEXT-READY: b.md")]), ("b.md", False))

    def test_not_mid_line(self):
        self.assertEqual(self.path([msg("user", self.ask), msg("assistant", "I will say CONTEXT-READY: x later")]), "")
        self.assertEqual(self.path([msg("user", self.ask), msg("assistant",
            "CONTEXT-READY: /p/HANDOFF.md (on branch docs/handoff, PR #65)")]), "/p/HANDOFF.md")


class Machine(unittest.TestCase):
    now = 1_000_000.0

    def test_above_threshold_nothing(self):
        self.assertEqual(r.step({}, 70, True, True, "", self.now), ("", {}))

    def test_busy_or_draft_waits(self):
        self.assertEqual(r.step({}, 50, False, True, "", self.now)[0], "")
        self.assertEqual(r.step({}, 50, True, False, "", self.now)[0], "")

    def test_full_cycle(self):
        act, st = r.step({}, 50, True, True, "", self.now)
        self.assertEqual((act, st["stage"], st["left"]), ("ask", "asked", 50))
        act, st2 = r.step(st, 48, False, True, "", self.now + 600)        # writing its handoff
        self.assertEqual((act, st2), ("", st))
        act, _ = r.step(st, 48, False, True, "HANDOFF.md", self.now + 600)  # READY but a new turn: wait
        self.assertEqual(act, "")
        act, _ = r.step(st, 48, True, True, "HANDOFF.md", self.now + 1200)
        self.assertEqual(act, "refresh")

    def test_no_answer_backs_off_then_asks_again(self):
        _, st = r.step({}, 50, True, True, "", self.now)
        for i in range(r.GIVE_UP - 1):
            act, st = r.step(st, 50, True, True, "", self.now)
            self.assertEqual(act, "")
        act, st = r.step(st, 50, True, True, "", self.now)
        self.assertEqual((act, st["stage"], st["n"]), ("give-up", "held", 1))
        self.assertTrue(r.held(st, self.now + 60))
        self.assertEqual(r.step(st, 50, True, True, "", self.now + 1800)[0], "")
        act, st = r.step(st, 50, True, True, "", self.now + 3601)
        self.assertEqual((act, st["n"]), ("ask", 1))
        held2 = {"stage": "held", "n": 2, "at": self.now}                  # second give-up: 2 h
        self.assertTrue(r.held(held2, self.now + 3601))
        self.assertFalse(r.held(held2, self.now + 7201))


class Texts(unittest.TestCase):
    def test_prompts(self):
        a = r.ASK.replace("{left}", "57")
        self.assertTrue(a.startswith("[agent-refresh] Your context is at 57% left. Start nothing new"))
        self.assertTrue(a.endswith("then reply exactly CONTEXT-READY: <path to the handoff>"))
        self.assertEqual(r.CONTINUE % "HANDOFF.md",
                         "Continue from your handoff: HANDOFF.md. Read it first, then carry on with the next step.")


    def test_ask_override_and_missing_agent_upgrade(self):
        d = tempfile.mkdtemp()
        shutil.copy(r.__file__, d)   # alone in a folder: no sibling agent-upgrade
        env = dict(os.environ, HOME=d, AGENT_UPGRADE_PATH="", AGENT_REFRESH_ASK="Save at {left}%; CONTEXT-READY: <path>")
        p = subprocess.run([sys.executable, os.path.join(d, "agent_refresh.py")], env=env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertIn("AGENT_UPGRADE_PATH", p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        p = subprocess.run([sys.executable, "-c", "import agent_refresh as r; print(r.ASK)"], env=dict(os.environ, AGENT_REFRESH_ASK=env["AGENT_REFRESH_ASK"]),
                           cwd=os.path.dirname(os.path.abspath(r.__file__)), capture_output=True, text=True)
        self.assertEqual(p.stdout.strip(), "[agent-refresh] Save at {left}%; CONTEXT-READY: <path>")


class Setup(unittest.TestCase):
    def test_write_false_writes_nothing(self):
        d = tempfile.mkdtemp()
        os.environ["XDG_CONFIG_HOME"] = d
        try:
            f = r.setup_systemd(write=False)
        finally:
            del os.environ["XDG_CONFIG_HOME"]
        self.assertEqual(sorted(os.path.basename(p) for p in f), ["agent-refresh.service", "agent-refresh.timer"])
        self.assertFalse(os.path.exists(os.path.join(d, "systemd")))
        self.assertIn(" once\n", f[os.path.join(d, "systemd/user/agent-refresh.service")])


    def test_environment_survives_systemd(self):
        self.assertEqual(r.unit_env("A", "at {left}% left"), "Environment=A='at {left}%% left'\n")
        self.assertEqual(r.unit_env("A", "a\\b\nc"), "Environment=A='a\\\\b\\nc'\n")


class Loops(unittest.TestCase):
    def test_interval_loop_is_kept_by_clear(self):
        self.assertTrue(r.scheduled("/loop 30m check CI"))
        self.assertTrue(r.scheduled("/loop 5m /babysit-prs"))
        self.assertTrue(r.scheduled("/loop check CI every 20m"))
        self.assertTrue(r.scheduled("/loop check CI every 5 minutes"))
        self.assertFalse(r.scheduled("/loop check every PR"))
        self.assertFalse(r.scheduled("/loop check CI"))
        self.assertFalse(r.scheduled("/loop /babysit-prs"))
        self.assertFalse(r.scheduled("/loop"))


class Clear(unittest.TestCase):
    """clear() and once() against a pretend pane whose key presses can be lost."""

    def pane(self, box="", lost=0, menu=True):
        P = {"box": box, "menu": False, "lost": lost, "sid": "old", "keys": [], "typed": 0}

        def send(pane, text):
            P.update(box=P["box"] + text, menu=menu, typed=P["typed"] + 1)

        def key(pane, k):
            P["keys"].append(k)
            if len(P["keys"]) > 1 and P["lost"]:   # the accept works, the submits after it are lost (what was seen)
                P["lost"] -= 1
            elif P["menu"]:
                P.update(menu=False, box="/clear [name]")
            elif P["box"]:
                P.update(box="", sid="new")
        fakes = {"send_text": send, "key": key, "box": lambda p: [P["box"]] if P["box"] else [], "screen": lambda p: "",
                 "menu_sel": lambda t: "/clear" if P["menu"] else "", "sess": lambda pid, k: P["sid"],
                 "untypable": lambda p: f"draft in box: {P['box']}" if P["box"] else "", "status": lambda p: "idle"}
        for k, v in fakes.items():
            m = mock.patch.object(r.au, k, v); m.start(); self.addCleanup(m.stop)
        m = mock.patch.object(r.time, "sleep", lambda n: None); m.start(); self.addCleanup(m.stop)
        return P

    def test_plain(self):
        P = self.pane()
        self.assertEqual((r.clear("p", "1", "old")[0], len(P["keys"])), (True, 2))
        P = self.pane(menu=False)
        self.assertEqual((r.clear("p", "1", "old")[0], len(P["keys"])), (True, 1))

    def test_lost_submit_is_pressed_again(self):
        self.pane(lost=3)
        self.assertTrue(r.clear("p", "1", "old")[0])
        P = self.pane(lost=99)
        self.assertFalse(r.clear("p", "1", "old")[0])
        self.assertLessEqual(len(P["keys"]), 9)

    def test_text_drawn_late_is_submitted_still(self):
        P, sec = self.pane(), [0]
        with mock.patch.object(r.time, "sleep", lambda n: sec.__setitem__(0, sec[0] + n)), \
                mock.patch.object(r.au, "box", lambda p: [P["box"]] if P["box"] and sec[0] >= 13 else []):
            self.assertEqual((r.clear("p", "1", "old")[0], len(P["keys"])), (True, 2))

    def test_a_failure_says_what_it_saw(self):
        self.pane(lost=99)
        self.assertRegex(r.clear("p", "1", "old")[1], r"9 presses; box '/clear \[name\]', menu closed, idle")

    def test_leftover_is_submitted_not_typed_again(self):
        P = self.pane(box="/clear [name]")
        self.assertEqual((r.clear("p", "1", "old")[0], P["typed"]), (True, 0))

    def test_a_draft_is_left(self):
        for box in ("/clear and more", "my draft"):
            P = self.pane(box=box)
            self.assertEqual((r.clear("p", "1", "old")[0], P["keys"], P["typed"]), (False, [], 0))

    def test_once_submits_its_own_leftover(self):
        late = msg("user", "also do X", origin={"kind": "human"}) + "\n"
        for box, more, out_, stage in (("/clear [name]", "", "refreshed", "done"), ("/clear [name]", late, "refreshed", "done"), ("my draft", "", "skip", "asked"),
                                       ("", late, "asked", "asked")):
            self.pane(box=box)
            t = os.path.join(tempfile.mkdtemp(), "t.jsonl")
            open(t, "w").write(msg("user", r.TAG + " save") + "\n" + msg("assistant", "CONTEXT-READY: /etc/hostname") + "\n" + more)
            os.makedirs(r.STATE, exist_ok=True)
            r.save("old", {"stage": "asked", "at": 0, "idle": 0, "n": 0})
            out = io.StringIO()
            with mock.patch.object(r, "sessions", lambda: [("p", "1", "old")]), mock.patch.object(r, "prepare", lambda: None), \
                    mock.patch.object(r.au, "transcript", lambda s: t), mock.patch.object(r.au, "say", lambda p, x: (True, "")), \
                    mock.patch.object(r, "loop_line", lambda p, s: ""), mock.patch.object(r, "handoff_exists", lambda p, x: True), \
                    mock.patch.object(r, "context_left", lambda s: 40.0), \
                    mock.patch.object(r.au, "relaunch", lambda: None), contextlib.redirect_stdout(out):
                r.once(False)
            self.assertIn(out_ + " p", out.getvalue())
            self.assertEqual(r.load("old")["stage"], stage)   # done: a resumed session is not cleared again


if __name__ == "__main__":
    unittest.main()
