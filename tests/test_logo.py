# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Tests for `--logo`: the spinning ASCII Tenstorrent icon renderer."""
import io
import math
import os
import re
import sys
import time
import unittest
from unittest.mock import MagicMock, patch

from tt_setup import logo as M


class TestLogoRenderer(unittest.TestCase):
    def setUp(self):
        self.r = M.LogoRenderer(80, 34)

    def _cells(self, levels):
        return sum(1 for row in levels for v in row if v)

    def test_frame_matches_grid_size(self):
        levels = self.r.levels(0.3, 0.0)
        self.assertEqual(len(levels), 34)
        self.assertTrue(all(len(row) == 80 for row in levels))

    def test_front_view_fills_a_solid_area_with_outlines(self):
        levels = self.r.levels(0.0, 0.0)
        flat = [v for row in levels for v in row]
        # The icon covers a good chunk of the frame, with shaded interior
        # cells and an outline around it.
        self.assertGreater(self._cells(levels), 500)
        self.assertIn(M.EDGE, flat)
        self.assertTrue(any(0 < v < M.EDGE for v in flat))

    def test_edge_on_view_is_a_narrow_sliver(self):
        front = self._cells(self.r.levels(0.0, 0.0))
        edge_on = self._cells(self.r.levels(0.0, math.pi / 2))
        self.assertLess(edge_on, front / 3)

    def test_every_frame_of_a_turn_draws_something(self):
        for step in range(24):
            self.assertGreater(self._cells(self.r.levels(0.3, step * math.pi / 12)), 0)

    def test_tiny_terminal_does_not_crash(self):
        levels = M.LogoRenderer(4, 4).levels(0.3, 1.0)
        self.assertEqual(len(levels), 4)

    def test_spin_lingers_on_the_front_view(self):
        dt = 0.01
        near_front = M._spin_angle(dt) - M._spin_angle(0)
        near_back = M._spin_angle(math.pi / 1.3 + dt) - M._spin_angle(math.pi / 1.3)
        self.assertLess(near_front, near_back)


class TestRenderText(unittest.TestCase):
    def test_plain_text_has_no_escape_codes(self):
        text = M.render_text(M.LogoRenderer(60, 24).levels(0.3, 0.5))
        self.assertNotIn("\x1b", text)
        self.assertIn("@", text)

    def test_colored_text_uses_palette(self):
        colors = M.palette("teal", truecolor=True)
        text = M.render_text(M.LogoRenderer(60, 24).levels(0.3, 0.5), colors)
        self.assertIn("\x1b[38;2;", text)
        # Stripping the colour leaves exactly the plain rendering.
        plain = M.render_text(M.LogoRenderer(60, 24).levels(0.3, 0.5))
        self.assertEqual(re.sub(r"\x1b\[[0-9;]*m", "", text), plain)

    def test_256_color_fallback(self):
        colors = M.palette(truecolor=False)
        self.assertTrue(all(c.startswith("\x1b[38;5;") for c in colors[1:]))

    def test_every_theme_builds_a_full_palette(self):
        teal = M.palette("teal")
        for theme in M.THEMES:
            colors = M.palette(theme)
            self.assertEqual(len(colors), M.EDGE + 1)
            if theme != "teal":
                self.assertNotEqual(colors, teal)


class TestRunLogo(unittest.TestCase):
    def setUp(self):
        # A fixed 80x24 terminal, so a small real terminal can't skip the animation.
        sizer = patch.object(M.shutil, "get_terminal_size", return_value=os.terminal_size((80, 24)))
        sizer.start()
        self.addCleanup(sizer.stop)

    def test_non_tty_prints_one_plain_frame(self):
        buf = io.StringIO()
        self.assertEqual(M.run_logo(stream=buf), 0)
        out = buf.getvalue()
        self.assertNotIn("\x1b", out)
        self.assertIn("@", out)

    def _tty(self):
        buf = io.StringIO()
        buf.isatty = lambda: True
        return buf

    def test_no_color_terminal_prints_one_plain_frame(self):
        buf = self._tty()
        fake = MagicMock(color_system="truecolor", no_color=True)
        with patch("tt_setup.console.console", fake):
            self.assertEqual(M.run_logo(stream=buf), 0)
        out = buf.getvalue()
        self.assertNotIn("\x1b", out)   # no alternate screen, no colour
        self.assertIn("@", out)

    def test_narrow_terminal_prints_one_plain_frame(self):
        buf = self._tty()
        with patch.object(M.shutil, "get_terminal_size", return_value=os.terminal_size((30, 40))):
            self.assertEqual(M.run_logo(stream=buf, truecolor=True), 0)
        self.assertNotIn("\x1b", buf.getvalue())

    def test_can_animate(self):
        self.assertTrue(M.can_animate(True, 80, 24))
        self.assertFalse(M.can_animate(False, 80, 24))
        self.assertFalse(M.can_animate(True, M.MIN_COLS - 1, 24))
        self.assertFalse(M.can_animate(True, 80, M.MIN_LINES - 1))


class TestIntro(unittest.TestCase):
    def setUp(self):
        # A fixed 80x24 terminal, so a small real terminal can't skip the animation.
        sizer = patch.object(M.shutil, "get_terminal_size", return_value=os.terminal_size((80, 24)))
        sizer.start()
        self.addCleanup(sizer.stop)

    def test_intro_only_on_an_interactive_terminal(self):
        self.assertTrue(M.intro_enabled(True, True, False, {}))
        self.assertFalse(M.intro_enabled(False, True, False, {}))   # piped stdout
        self.assertFalse(M.intro_enabled(True, False, False, {}))   # piped stdin

    def test_intro_respects_opt_outs(self):
        self.assertFalse(M.intro_enabled(True, True, True, {}))     # --no-clear
        self.assertFalse(M.intro_enabled(True, True, False, {"CI": "true"}))
        for value in ("1", "true", "yes"):
            self.assertFalse(M.intro_enabled(True, True, False, {"TT_STUDIO_NO_INTRO": value}))
        for value in ("", "0", "false"):
            self.assertTrue(M.intro_enabled(True, True, False, {"TT_STUDIO_NO_INTRO": value}))

    def test_intro_settles_on_the_front_view(self):
        self.assertAlmostEqual(M._intro_pose(M.INTRO_SPIN)[1], 0.0)
        self.assertAlmostEqual(M._intro_pose(M.INTRO_SPIN + 5)[1], 0.0)
        self.assertAlmostEqual(M._intro_pose(0)[1], -2 * math.pi)

    def test_play_intro_draws_welcome_and_restores_screen(self):
        buf = io.StringIO()
        with patch.multiple(M, INTRO_SPIN=0.05, INTRO_TYPE_START=0.0, INTRO_TYPE=0.05,
                            INTRO_REVEAL=0.0, INTRO_HOLD=0.0, INTRO_DISSOLVE=0.05):
            M.play_intro("mint", stream=buf, stdin=io.StringIO(), truecolor=True)
        out = buf.getvalue()
        self.assertTrue(out.startswith("\x1b[?1049h"))
        # Leaves the alternate screen and clears the main one in one write, so
        # the shell's old output never flashes before the stepper paints.
        self.assertTrue(out.endswith("\x1b[?1049l\x1b[2J\x1b[H"))
        self.assertIn(M.INTRO_TITLE, out)
        self.assertIn("@", out)

    def test_play_intro_shows_context_line(self):
        buf = io.StringIO()
        with patch.multiple(M, INTRO_SPIN=0.05, INTRO_TYPE_START=0.0, INTRO_TYPE=0.05,
                            INTRO_REVEAL=0.0, INTRO_HOLD=0.1, INTRO_DISSOLVE=0.05):
            M.play_intro(stream=buf, stdin=io.StringIO(), truecolor=True,
                         context="main  ·  ~/tt-studio")
        self.assertIn("main  ·  ~/tt-studio", buf.getvalue())

    def test_play_intro_strips_control_characters_from_context(self):
        buf = io.StringIO()
        with patch.multiple(M, INTRO_SPIN=0.05, INTRO_TYPE_START=0.0, INTRO_TYPE=0.05,
                            INTRO_REVEAL=0.0, INTRO_HOLD=0.1, INTRO_DISSOLVE=0.05):
            M.play_intro(stream=buf, stdin=io.StringIO(), truecolor=True,
                         context="main  ·  ~/evil\x1b]0;pwned\x07\n\x9bdir")
        out = buf.getvalue()
        self.assertIn("~/evil]0;pwneddir", out)
        self.assertNotIn("\x1b]0;", out)
        self.assertNotIn("\x07", out)
        self.assertNotIn("\x9b", out)
        self.assertEqual(M._printable("a\tb\x1bc\x7fd\x85e·"), "abcde·")

    def test_play_intro_skipped_without_color_or_room(self):
        buf = io.StringIO()
        fake = MagicMock(color_system=None, no_color=False)
        with patch("tt_setup.console.console", fake):
            self.assertFalse(M.play_intro(stream=buf, stdin=io.StringIO()))
        self.assertEqual(buf.getvalue(), "")
        with patch.object(M.shutil, "get_terminal_size", return_value=os.terminal_size((80, 8))):
            self.assertFalse(M.play_intro(stream=buf, stdin=io.StringIO(), truecolor=True))
        self.assertEqual(buf.getvalue(), "")

    def test_windows_keypress_skips_the_intro(self):
        # No termios (Windows): a key seen by msvcrt jumps to the dissolve.
        keys = ["x"]
        msvcrt = MagicMock()
        msvcrt.kbhit.side_effect = lambda: bool(keys)
        msvcrt.getwch.side_effect = lambda: keys.pop()
        stdin = MagicMock()
        stdin.isatty.return_value = True
        buf = io.StringIO()
        with patch.dict(sys.modules, {"termios": None, "tty": None, "msvcrt": msvcrt}), \
                patch.multiple(M, INTRO_SPIN=0.05, INTRO_TYPE_START=0.0, INTRO_TYPE=0.05,
                               INTRO_REVEAL=0.0, INTRO_HOLD=30.0, INTRO_DISSOLVE=0.05):
            start = time.monotonic()
            self.assertTrue(M.play_intro(stream=buf, stdin=stdin, truecolor=True))
        self.assertLess(time.monotonic() - start, 5.0)   # didn't sit out the 30 s hold
        self.assertEqual(keys, [])
        self.assertTrue(buf.getvalue().endswith("\x1b[?1049l\x1b[2J\x1b[H"))

    def test_text_timeline(self):
        typed, revealed, dissolve = M._intro_marks()
        self.assertEqual(M._typed(M.INTRO_TITLE, 0), "")
        mid = M._typed(M.INTRO_TITLE, M.INTRO_TYPE_START + M.INTRO_TYPE / 2)
        self.assertTrue(0 < len(mid) < len(M.INTRO_TITLE))
        self.assertTrue(M.INTRO_TITLE.startswith(mid))
        self.assertEqual(M._typed(M.INTRO_TITLE, typed), M.INTRO_TITLE)
        # The subtitle fades in only after the title is done, then holds.
        self.assertEqual(M._reveal(typed), 0.0)
        self.assertEqual(M._reveal(revealed), 1.0)
        self.assertLess(revealed, dissolve)

    def test_typing_title_stays_anchored(self):
        full = M._centered(M.INTRO_TITLE, 80)
        partial = M._centered("Wel", 80, full=M.INTRO_TITLE)
        self.assertEqual(full.index("W"), partial.index("W"))

    def test_dissolve_empties_the_frame(self):
        levels = M.LogoRenderer(40, 16).levels(0.12, 0.0)
        mask = M._dissolve_mask(16, 40)
        def count(lv):
            return sum(1 for row in lv for v in row if v)

        half = count(M._dissolve_levels(levels, mask, 0.5))
        self.assertEqual(M._dissolve_levels(levels, mask, 0.0), levels)
        self.assertTrue(0 < half < count(levels))
        self.assertEqual(count(M._dissolve_levels(levels, mask, 1.0)), 0)
        self.assertEqual(M._dissolve_text("Welcome", mask[0], 1.0).strip(), "")


if __name__ == "__main__":
    unittest.main()
