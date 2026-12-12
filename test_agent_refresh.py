"""Stdlib tests: context computation, the state machine, prompt texts, the CONTEXT-READY reply. python3 test_agent_refresh.py
Needs agent-upgrade (AGENT_UPGRADE_PATH, ~/.local/share/agent-upgrade or a sibling checkout): CI checks it out."""
import json, os, shutil, subprocess, sys, tempfile, time, unittest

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

    def test_none_without_usage(self):
        self.assertIsNone(r.left_from_lines([msg("user", "hi")], 200000))

    def test_status_line_record_wins(self):
        os.makedirs(r.CTX, exist_ok=True)
        open(os.path.join(r.CTX, "s1"), "w").write("42.5\n")
        self.assertEqual(r.context_left("s1"), 42.5)
        self.assertIsNone(r.context_left("no-such-session"))


class Ready(unittest.TestCase):
    ask = r.ASK.replace("{left}", "55")

    def test_after_the_ask(self):
        self.assertEqual(r.ready_path([msg("user", self.ask), msg("assistant", "Done.\nCONTEXT-READY: `HANDOFF.md`")]),
                         "HANDOFF.md")

    def test_an_answer_before_a_new_ask_does_not_count(self):
        self.assertEqual(r.ready_path([msg("user", self.ask), msg("assistant", "CONTEXT-READY: a.md"),
                                       msg("user", self.ask)]), "")

    def test_not_mid_line(self):
        self.assertEqual(r.ready_path([msg("user", self.ask), msg("assistant", "I will say CONTEXT-READY: x later")]), "")
        self.assertEqual(r.ready_path([msg("user", self.ask), msg("assistant",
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


class Loops(unittest.TestCase):
    def test_interval_loop_is_kept_by_clear(self):
        self.assertTrue(r.scheduled("/loop 30m check CI"))
        self.assertTrue(r.scheduled("/loop 5m /babysit-prs"))
        self.assertFalse(r.scheduled("/loop check CI"))
        self.assertFalse(r.scheduled("/loop /babysit-prs"))
        self.assertFalse(r.scheduled("/loop"))

if __name__ == "__main__":
    unittest.main()
