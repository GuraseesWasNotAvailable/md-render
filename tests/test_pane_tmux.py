"""The tmux pane backend, end to end, inside an isolated tmux server.

Each test starts its own tmux server on a unique -L socket, with no config file and a
private HOME, so it never touches a tmux server or Rex terminal the tests run in. A shell in
the first pane runs md-render the way a person would, and the test watches from outside.

Skipped unless tmux is installed and the script under test has the tmux backend. Set
MD_RENDER_REQUIRE_TMUX=1 to turn those skips into failures, for a CI job that must run it.
"""
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

try:
    from . import support
except ImportError:  # run as plain modules: python -m unittest discover -s tests
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import support

TMUX = shutil.which("tmux")
REQUIRE = os.environ.get("MD_RENDER_REQUIRE_TMUX") == "1"
if not TMUX:
    WHY_NOT = "tmux is not installed"
elif not support.has_tmux_backend():
    WHY_NOT = "the script under test has no tmux pane backend"
else:
    WHY_NOT = None

WAIT = 15.0  # seconds allowed for anything tmux or md-render does
FIXTURE = support.fixture("release-plan.md")
HEADING = "Fernpad 2.4 release plan"
SESSION = "md-render-test"
EXPECT = {  # --split: where the new pane sits, as (left, top) compared with the first pane
    "right": (1, 0), "left": (-1, 0), "below": (0, 1), "above": (0, -1)}


def read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def sign(x):
    return (x > 0) - (x < 0)


@unittest.skipIf(WHY_NOT and not REQUIRE, WHY_NOT or "")
class TmuxPaneTest(unittest.TestCase):

    # ------------------------------------------------------------ server

    def setUp(self):
        if WHY_NOT:
            self.fail("MD_RENDER_REQUIRE_TMUX=1, but " + WHY_NOT)
        self.socket = "md-render-test-%d-%s" % (os.getpid(), uuid.uuid4().hex[:8])
        self.home = tempfile.mkdtemp(prefix="md-render-tmux-")
        self.addCleanup(shutil.rmtree, self.home, True)
        self.cache = os.path.join(self.home, ".cache")
        self.outputs = os.path.join(self.home, "runs")
        os.makedirs(self.outputs)
        self.count = 0
        # No REX_BLOCK, TMUX or TMUX_PANE from the outer terminal, a private HOME for
        # md-render's pane record and for tmux, and no inherited size.
        self.env = support.clean_env(extra={
            "HOME": self.home,
            "XDG_CACHE_HOME": self.cache,
            "XDG_CONFIG_HOME": os.path.join(self.home, ".config"),
            "TERM": os.environ.get("TERM") or "xterm-256color",
            "COLUMNS": None,
            "LINES": None,
        })
        self.addCleanup(self.kill_server)  # runs even when setUp fails after this line
        self.tmux("-f", os.devnull, "new-session", "-d", "-s", SESSION, "-x", "200", "-y", "50", "sh")
        panes = self.panes()
        self.assertEqual(len(panes), 1, panes)
        self.anchor = next(iter(panes))
        self.anchor_width = self.geometry(self.anchor)[2]

    def tearDown(self):
        self.kill_server()

    def kill_server(self):
        subprocess.run([TMUX, "-L", self.socket, "kill-server"], env=self.env,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=20)

    def tmux(self, *args):
        proc = subprocess.run([TMUX, "-L", self.socket] + list(args), env=self.env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=20)
        if proc.returncode != 0:
            self.fail("tmux %s failed: %s" % (" ".join(args), proc.stderr.decode("utf-8", "replace").strip()))
        return proc.stdout.decode("utf-8", "replace")

    # ------------------------------------------------------------ looking at panes

    def panes(self):
        """{pane id: start command} for every pane on the test server."""
        rows = {}
        for line in self.tmux("list-panes", "-a", "-F", "#{pane_id} #{pane_start_command}").splitlines():
            pane, _, command = line.partition(" ")
            if pane:
                rows[pane] = command
        return rows

    def md_panes(self):
        return [pane for pane, command in self.panes().items() if "--in-pane" in command]

    def capture(self, pane):
        """The text on the pane's screen now, or '' when the pane is gone."""
        proc = subprocess.run([TMUX, "-L", self.socket, "capture-pane", "-p", "-t", pane],
                              env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=20)
        return proc.stdout.decode("utf-8", "replace") if proc.returncode == 0 else ""

    def geometry(self, pane):
        """(left, top, width, height) of a pane, in cells."""
        fields = self.tmux("display-message", "-p", "-t", pane,
                           "#{pane_left} #{pane_top} #{pane_width} #{pane_height}").split()
        return tuple(int(x) for x in fields)

    def active_pane(self):
        for line in self.tmux("list-panes", "-t", self.anchor, "-F", "#{pane_id} #{pane_active}").splitlines():
            pane, _, active = line.partition(" ")
            if active.strip() == "1":
                return pane
        return None

    def describe(self):
        """Every pane with its start command and the top of its screen, for failure messages."""
        try:
            panes = self.panes()
        except AssertionError as e:
            return "(could not list panes: %s)" % e
        out = []
        for pane, command in panes.items():
            out.append("pane %s, started as: %s" % (pane, command))
            out.extend("  | " + ln for ln in self.capture(pane).rstrip().splitlines()[:20])
        return "\n".join(out)

    def wait_until(self, what, check):
        """Poll check() until it returns something true, or fail after WAIT seconds."""
        deadline = time.monotonic() + WAIT
        while True:
            result = check()
            if result:
                return result
            if time.monotonic() > deadline:
                self.fail("waited %.0f s for %s\n%s" % (WAIT, what, self.describe()))
            time.sleep(0.05)

    def wait_for_text(self, pane, text):
        self.wait_until("%r on the screen of pane %s" % (text, pane), lambda: text in self.capture(pane))

    # ------------------------------------------------------------ running md-render

    def md(self, *args):
        """Type an md-render command at the shell prompt of the first pane and wait for it to
        finish. Returns (exit code, everything it printed)."""
        self.count += 1
        out = os.path.join(self.outputs, "%d.out" % self.count)
        rc = os.path.join(self.outputs, "%d.rc" % self.count)
        command = " ".join(shlex.quote(a) for a in [sys.executable, support.SCRIPT] + list(args))
        line = "%s >%s 2>&1; echo $? >%s" % (command, shlex.quote(out), shlex.quote(rc))
        self.tmux("send-keys", "-t", self.anchor, "-l", line)
        self.tmux("send-keys", "-t", self.anchor, "Enter")
        code = self.wait_until("`md-render %s` to finish in the first pane" % " ".join(args),
                               lambda: read(rc).strip())
        return int(code), read(out)

    def open_pane(self, *extra, focus=False):
        """md-render --pane on the fixture from the first pane. Returns (new pane id, output)."""
        before = set(self.md_panes())
        args = ["--pane"] + ([] if focus else ["--no-focus"]) + [FIXTURE] + list(extra)
        code, out = self.md(*args)
        self.assertEqual(code, 0, out)
        new = self.wait_until("a new md-render pane", lambda: [p for p in self.md_panes() if p not in before])
        self.assertEqual(len(new), 1, self.describe())
        return new[0], out

    # ------------------------------------------------------------ tests

    def test_pane_opens_beside_and_shows_the_file(self):
        pane, out = self.open_pane()
        panes = self.panes()
        self.assertEqual(sorted(panes), sorted([self.anchor, pane]))
        self.assertIn("--in-pane", panes[pane])
        self.wait_for_text(pane, HEADING)
        self.assertIn(pane, out)  # the first pane is told which pane opened
        self.assertIn("release-plan.md", out)
        self.assertEqual(self.active_pane(), self.anchor)  # --no-focus

    def test_pane_takes_the_focus_without_no_focus(self):
        pane, _ = self.open_pane(focus=True)
        self.wait_until("the new pane to be active", lambda: self.active_pane() == pane)

    def test_auto_split_follows_the_pane_width(self):
        # A wide first pane splits to the right, a narrow one below. 120 columns is the line.
        for cols in (200, 100):
            with self.subTest(columns=cols):
                self.md("--close")  # leave the first pane alone in the window, then size the window
                self.wait_until("the first pane to be alone", lambda: list(self.panes()) == [self.anchor])
                self.tmux("resize-window", "-t", SESSION, "-x", str(cols), "-y", "50")
                self.wait_until("the first pane to be %d columns wide" % cols,
                                lambda: self.geometry(self.anchor)[2] == cols)
                pane, out = self.open_pane()
                direction = "below" if cols < 120 else "right"
                self.check_side(pane, direction)
                self.assertIn(direction, out)

    def test_split_directions(self):
        for direction in ("right", "below", "left", "above"):
            with self.subTest(direction=direction):
                pane, out = self.open_pane("--split", direction)
                self.wait_until("only one md-render pane", lambda: len(self.panes()) == 2)
                self.check_side(pane, direction)
                self.assertIn(direction, out)

    def check_side(self, pane, direction):
        left, top, _, _ = self.geometry(pane)
        a_left, a_top, _, _ = self.geometry(self.anchor)
        self.assertEqual((sign(left - a_left), sign(top - a_top)), EXPECT[direction],
                         "%s pane at %s, first pane at %s" % (direction, (left, top), (a_left, a_top)))

    def test_ratio_sets_the_new_panes_share(self):
        pane, _ = self.open_pane("--split", "right", "--ratio", "30")
        width = self.geometry(pane)[2]
        expected = self.anchor_width * 30 // 100
        self.assertLessEqual(abs(width - expected), 3, "pane is %d columns, expected about %d" % (width, expected))

    def test_second_pane_call_replaces_the_first(self):
        first, _ = self.open_pane()
        self.wait_for_text(first, HEADING)
        second, _ = self.open_pane("-s", "Rollout")
        self.assertNotEqual(first, second)
        self.wait_until("the old pane to close", lambda: first not in self.panes())
        self.assertEqual(sorted(self.panes()), sorted([self.anchor, second]))
        self.wait_for_text(second, "General availability")

    def test_close_from_the_first_pane(self):
        pane, _ = self.open_pane()
        self.wait_for_text(pane, HEADING)
        code, out = self.md("--close")
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"(?i)closed")
        self.wait_until("the md-render pane to close", lambda: list(self.panes()) == [self.anchor])
        code, out = self.md("--close")  # nothing left to close
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"(?i)\bno\b.*\bpane\b")
        self.assertEqual(list(self.panes()), [self.anchor])

    def test_q_closes_the_pane(self):
        pane, _ = self.open_pane()
        self.wait_for_text(pane, HEADING)
        self.tmux("send-keys", "-t", pane, "q")
        self.wait_until("the md-render pane to exit", lambda: pane not in self.panes())
        self.assertEqual(list(self.panes()), [self.anchor])

    def test_close_never_kills_a_pane_it_did_not_open(self):
        pane, _ = self.open_pane()
        self.wait_for_text(pane, HEADING)
        other = self.tmux("split-window", "-d", "-t", self.anchor, "-P", "-F", "#{pane_id}", "sh").strip()
        self.assertIn(other, self.panes())
        # Make md-render's record of its pane name the plain shell pane instead.
        token = re.compile(re.escape(pane) + r"(?!\d)")
        records = []
        for folder, _, files in os.walk(self.cache):
            for name in files:
                path = os.path.join(folder, name)
                if token.search(read(path)):
                    records.append(path)
        if not records:
            message = "found no file under %s that records pane %s" % (self.cache, pane)
            if REQUIRE:
                self.fail(message)
            self.skipTest(message)
        for path in records:
            text = read(path)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(token.sub(other, text))
        code, out = self.md("--close")
        self.assertEqual(code, 0, out)
        self.assertIn(other, self.panes(), "--close killed a pane md-render did not open\n" + out)


@unittest.skipUnless(TMUX, "tmux is not installed")
class TmuxFallbackTest(unittest.TestCase):
    """When tmux is named but cannot be reached, --pane still shows the file in place."""

    def test_unreachable_tmux_server_prints_here(self):
        gone = os.path.join(tempfile.gettempdir(), "md-render-test-%s" % uuid.uuid4().hex, "socket")
        with tempfile.TemporaryDirectory(prefix="md-render-home-") as home:
            code, out, err = support.run([FIXTURE, "--pane"], env_extra={
                "TMUX": gone + ",1,0", "TMUX_PANE": "%9999",
                "HOME": home, "XDG_CACHE_HOME": os.path.join(home, ".cache")})
        self.assertEqual(code, 0, err)
        self.assertIn(HEADING, out)
        self.assertIn("pane", err.lower())


if __name__ == "__main__":
    unittest.main()
