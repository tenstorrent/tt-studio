# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""`python run.py --logo`: a spinning 3D ASCII Tenstorrent icon.

The three polygons of the Tenstorrent mark (from docs/assets/tt_logo.svg) are
extruded into a slab, spun around the vertical axis, lit by a point light and
z-buffered onto the character grid. Face edges are outlined so the pieces stay
readable at any angle, and the spin slows as the mark faces the viewer.
Themes: teal (default) and mint from Vesper, or the legacy purple.

Stdlib only (the launcher venv has no numpy): points are sampled about once
per character cell and faces turned away from the camera are skipped, which
keeps a full-terminal frame to a few milliseconds.

The animation draws straight to the terminal (alternate screen, raw ANSI)
rather than through Rich: it repaints the whole screen ~30 times a second, and
Rich's Live would add a full render pass per frame for no benefit here.
"""

import math
import os
import shutil
import signal
import sys
import time

# The three polygons of the icon, verbatim from the logo SVG (y points down).
ICON = (
    ((266.3, 207.5), (180.3, 257.1), (94.3, 207.5), (94.3, 306.8),
     (180.3, 356.4), (266.3, 306.8)),
    ((266.3, 108.2), (180.3, 157.8), (94.3, 108.2), (94.3, 207.5),
     (8.3, 157.8), (8.3, 58.5), (94.3, 8.8)),
    ((266.3, 207.5), (352.3, 157.8), (352.3, 58.5), (266.3, 8.8)),
)

RAMP = " .:-=+*%#"   # dark -> bright; index 0 is empty space
EDGE = len(RAMP)      # extra level for outlines, drawn as "@"
DEPTH = 0.24          # slab thickness, in icon half-heights
CAMERA = 5.0          # camera distance, in icon half-heights
LIGHT = (-2.2, 2.6, -3.0)   # point light, up-left of the camera

# Colour ramps for the shading levels (dark -> bright) plus the outline colour.
# teal and mint follow the Vesper dark-theme ramps; purple is the legacy mark.
THEMES = {
    "teal": (("#0d4659", "#0f546b", "#136b86", "#1a8fb2", "#46afd2", "#7dcde8"), "#e7f7fd"),
    "mint": (("#0b3a33", "#0f5247", "#16705f", "#22947c", "#39c6ac", "#6fd9c4"), "#effcf8"),
    "purple": (("#2a2160", "#3b2f8a", "#5242c0", "#7c68fa", "#9c91e3", "#b9b0f0"), "#f6f4ff"),
}
DEFAULT_THEME = "teal"

# Below this the animation is unreadable: `--logo` prints one still frame
# instead and the startup intro is skipped.
MIN_COLS, MIN_LINES = 40, 12


def _polygons():
    """The icon centred on the origin, y up, scaled to half-height 1."""
    xs = [x for p in ICON for x, _ in p]
    ys = [y for p in ICON for _, y in p]
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    half = (max(ys) - min(ys)) / 2
    return [[((x - cx) / half, -(y - cy) / half) for x, y in p] for p in ICON]


def _inside(poly, px, py):
    """Even-odd point-in-polygon test."""
    hit = False
    j = len(poly) - 1
    for i in range(len(poly)):
        x1, y1 = poly[i]
        x2, y2 = poly[j]
        if (y1 > py) != (y2 > py) and px < x1 + (py - y1) * (x2 - x1) / (y2 - y1):
            hit = not hit
        j = i
    return hit


def build_faces(step_x, step_y):
    """Sample the extruded icon's surface.

    Returns a list of faces, each ``(face_id, normal, anchor, points)``: a unit
    normal, one point on the face (for back-face culling) and the sample points.
    ``step_x`` / ``step_y`` are the sample spacings across / down the screen.
    """
    faces = []
    nz = max(2, int(DEPTH / step_x) + 1)
    zs = [-DEPTH / 2 + DEPTH * k / (nz - 1) for k in range(nz)]
    for pi, poly in enumerate(_polygons()):
        base = (pi + 1) * 16
        x0 = min(x for x, _ in poly)
        x1 = max(x for x, _ in poly)
        y0 = min(y for _, y in poly)
        y1 = max(y for _, y in poly)
        flat = []
        y = y0 + step_y / 2
        while y < y1:
            x = x0 + step_x / 2
            while x < x1:
                if _inside(poly, x, y):
                    flat.append((x, y))
                x += step_x
            y += step_y
        for j, z in enumerate((-DEPTH / 2, DEPTH / 2)):      # front, back
            normal = (0.0, 0.0, -1.0 if j == 0 else 1.0)
            pts = [(x, y, z) for x, y in flat]
            faces.append((base + j, normal, (poly[0][0], poly[0][1], z), pts))

        # Side walls, one per edge, with the normal pointing outward.
        area = sum(poly[i][0] * poly[i - 1][1] - poly[i - 1][0] * poly[i][1]
                   for i in range(len(poly)))
        sign = -1.0 if area > 0 else 1.0
        for i in range(len(poly)):
            (ax, ay), (bx, by) = poly[i], poly[(i + 1) % len(poly)]
            ex, ey = bx - ax, by - ay
            length = math.hypot(ex, ey)
            normal = (sign * ey / length, -sign * ex / length, 0.0)
            n = max(2, int(length / min(step_x, step_y)) + 1)
            pts = [(ax + ex * t / (n - 1), ay + ey * t / (n - 1), z)
                   for t in range(n) for z in zs]
            faces.append((base + 2 + i, normal, (ax, ay, 0.0), pts))
    return faces


def _rotation(tilt, spin):
    """Row-major 3x3: spin about Y, then tilt about X."""
    cs, ss = math.cos(spin), math.sin(spin)
    ct, st = math.cos(tilt), math.sin(tilt)
    return ((cs, 0.0, ss),
            (st * ss, ct, -st * cs),
            (-ct * ss, st, ct * cs))


def _apply(m, v):
    return (m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
            m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
            m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2])


class LogoRenderer:
    """Renders frames of the spinning icon for a fixed ``cols`` x ``rows`` grid."""

    def __init__(self, cols, rows):
        self.cols, self.rows = cols, rows
        # Character cells are ~2x taller than wide.
        self.scale = max(1.0, min(rows * 0.42, cols * 0.42 / 2.0))
        cell_x = 1.0 / (2.0 * self.scale)
        cell_y = 1.0 / self.scale
        self.faces = build_faces(cell_x * 0.7, cell_y * 0.7)

    def levels(self, tilt, spin):
        """One frame as rows of shading levels (0 empty, ``EDGE`` outline)."""
        cols, rows = self.cols, self.rows
        size = cols * rows
        depth = [0.0] * size     # 1/z of the nearest point; 0 = empty
        face = [0] * size
        level = [0] * size
        m = _rotation(tilt, spin)
        k = self.scale * CAMERA
        half_c, half_r = cols / 2.0, rows / 2.0
        lx, ly, lz = LIGHT
        top = len(RAMP) - 1
        m00, m01, m02 = m[0]
        m10, m11, m12 = m[1]
        m20, m21, m22 = m[2]

        for fid, normal, anchor, pts in self.faces:
            nx, ny, nz = _apply(m, normal)
            ax, ay, az = _apply(m, anchor)
            # Back-face cull: skip faces pointing away from the camera.
            if nx * ax + ny * ay + nz * (az + CAMERA) >= 0:
                continue
            for x, y, z in pts:
                rx = m00 * x + m01 * y + m02 * z
                ry = m10 * x + m11 * y + m12 * z
                rz = m20 * x + m21 * y + m22 * z
                ooz = 1.0 / (rz + CAMERA)
                sx = int(half_c + 2.0 * k * rx * ooz)
                sy = int(half_r - k * ry * ooz)
                if not (0 <= sx < cols and 0 <= sy < rows):
                    continue
                i = sy * cols + sx
                if ooz <= depth[i]:
                    continue
                depth[i] = ooz
                face[i] = fid
                dx, dy, dz = lx - rx, ly - ry, lz - rz
                d = math.sqrt(dx * dx + dy * dy + dz * dz)
                lum = (nx * dx + ny * dy + nz * dz) / d * (4.2 / d) ** 2
                shade = 0.08 + 0.92 * min(1.0, max(0.0, lum))
                level[i] = max(1, min(top, round(shade * top)))

        # Outline: a cell that borders empty space or another face and is the
        # nearer of the two, so lines stay one cell thick.
        out = []
        for r in range(rows):
            row = []
            for c in range(cols):
                i = r * cols + c
                v = level[i]
                if v:
                    f, d = face[i], depth[i]
                    for rr, cc in ((r, c - 1), (r, c + 1), (r - 1, c), (r + 1, c)):
                        if 0 <= rr < rows and 0 <= cc < cols:
                            j = rr * cols + cc
                            if face[j] != f and d > depth[j] + 1e-4:
                                v = EDGE
                                break
                        else:
                            v = EDGE
                            break
                row.append(v)
            out.append(row)
        return out


def _rgb(hex_color):
    h = hex_color.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _fg(rgb, truecolor):
    if truecolor:
        r, g, b = rgb
        return f"\x1b[38;2;{r};{g};{b}m"
    q = [0 if c < 48 else 1 if c < 115 else (c - 35) // 40 for c in rgb]
    return f"\x1b[38;5;{16 + 36 * q[0] + 6 * q[1] + q[2]}m"


def palette(theme=DEFAULT_THEME, truecolor=True):
    """ANSI colour per shading level (index 0 unused), plus the outline."""
    ramp, outline = THEMES[theme]
    stops = [_rgb(s) for s in ramp]
    pal = [""]
    for lvl in range(1, len(RAMP)):
        t = (lvl - 1) / (len(RAMP) - 2) * (len(stops) - 1)
        lo = int(t)
        hi = min(lo + 1, len(stops) - 1)
        f = t - lo
        pal.append(_fg(tuple(round(a + (b - a) * f) for a, b in zip(stops[lo], stops[hi])),
                       truecolor))
    pal.append(_fg(_rgb(outline), truecolor))
    return pal


def render_text(levels, colors=None):
    """Turn a frame of levels into text, coloured when ``colors`` is given."""
    lines = []
    for row in levels:
        parts, cur = [], -1
        for v in row:
            if colors and v and v != cur:
                parts.append(colors[v])
                cur = v
            parts.append("@" if v == EDGE else RAMP[v])
        line = "".join(parts).rstrip()
        lines.append(line + ("\x1b[0m" if colors and cur != -1 else ""))
    return "\n".join(lines)


def _spin_angle(t, speed=1.3, linger=0.55):
    """Spin angle at time ``t``: slower facing the viewer, faster past the back."""
    theta = t * speed
    return theta - linger * math.sin(theta)


def _color_support(truecolor):
    """``(has_color, truecolor)`` for the terminal. An explicit ``truecolor``
    means the caller already knows the terminal does colour; otherwise ask
    Rich, which honours NO_COLOR and TERM=dumb."""
    if truecolor is not None:
        return True, truecolor
    from tt_setup.console import console
    has_color = bool(console.color_system) and not console.no_color
    return has_color, console.color_system == "truecolor"


def can_animate(has_color, cols, lines):
    """Whether the terminal can show the animation: colour, and enough room."""
    return has_color and cols >= MIN_COLS and lines >= MIN_LINES


def _static_frame(out):
    """Print one plain (escape-free) frame of the logo."""
    cols = min(shutil.get_terminal_size((80, 24)).columns, 80)
    frame = LogoRenderer(cols, cols * 2 // 5).levels(0.3, 0.5)
    out.write(render_text(frame) + "\n")
    out.flush()


def run_logo(theme=DEFAULT_THEME, stream=None, truecolor=None):
    """Spin the logo until Ctrl-C. Returns a process exit code.

    Not a terminal (piped/redirected), no colour support (NO_COLOR, TERM=dumb)
    or a terminal too small to read it: print one plain frame and return.
    """
    out = stream or sys.stdout
    if not out.isatty():
        _static_frame(out)
        return 0

    has_color, truecolor = _color_support(truecolor)
    ts = shutil.get_terminal_size((80, 24))
    if not can_animate(has_color, ts.columns, ts.lines):
        _static_frame(out)
        return 0
    colors = palette(theme, truecolor)
    hint = "\x1b[2m  Ctrl-C to exit\x1b[0m"

    def restore(*_):
        out.write("\x1b[0m\x1b[?25h\x1b[?1049l")
        out.flush()

    def on_signal(*_):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, on_signal)
    out.write("\x1b[?1049h\x1b[?25l\x1b[2J")   # alternate screen, hide cursor
    renderer, size = None, None
    fps = 30.0
    t0 = time.monotonic()
    try:
        while True:
            ts = shutil.get_terminal_size((80, 24))
            current = (ts.columns, max(4, ts.lines - 1))
            if current != size:
                size = current
                renderer = LogoRenderer(*size)
                out.write("\x1b[2J")
            t = time.monotonic() - t0
            frame = renderer.levels(0.3 + 0.12 * math.sin(t * 0.7), _spin_angle(t))
            text = render_text(frame, colors).split("\n")
            # Clear to end of line so a shorter row never leaves stale glyphs.
            out.write("\x1b[H" + "\x1b[K\n".join(text) + "\x1b[K\n" + hint + "\x1b[K")
            out.flush()
            time.sleep(max(0.0, 1.0 / fps - (time.monotonic() - t0) % (1.0 / fps)))
    except KeyboardInterrupt:
        pass
    finally:
        restore()
        signal.signal(signal.SIGTERM, previous)
    return 0


# ── Startup intro ─────────────────────────────────────────────────────────────

# Timeline: the logo spins and settles; the title types in as it settles; the
# subtitle and context line fade in under it; everything holds, then dissolves.
INTRO_SPIN = 2.2        # seconds for one eased turn that settles on the front view
INTRO_TYPE_START = 1.5  # when the title starts typing (just before the spin settles)
INTRO_TYPE = 1.5        # seconds the title takes to type in
INTRO_REVEAL = 0.7      # seconds for the subtitle + context line to fade in after it
INTRO_HOLD = 1.2        # seconds to rest on the finished frame
INTRO_DISSOLVE = 1.0    # seconds for the frame to dissolve before startup takes over
INTRO_TITLE = "Welcome to TT Studio"
INTRO_SUBTITLE = "AI model development & deployment on Tenstorrent hardware"


def intro_enabled(stdout_tty, stdin_tty, no_clear, env):
    """Whether `python run.py` should open with the spinning-logo intro.

    Only on an interactive terminal; never under --no-clear (which promises to
    keep the screen as-is), in CI, or with TT_STUDIO_NO_INTRO set.
    """
    if not (stdout_tty and stdin_tty) or no_clear:
        return False
    opted_out = env.get("TT_STUDIO_NO_INTRO", "").strip().lower() not in ("", "0", "false", "no")
    return not (env.get("CI") or opted_out)


def _intro_pose(t):
    """(tilt, spin) at ``t`` seconds: one turn easing out onto the front view."""
    u = min(1.0, t / INTRO_SPIN)
    ease = (1.0 - u) ** 3
    return 0.12 + 0.25 * ease, -2.0 * math.pi * ease


def _intro_marks():
    """(title typed, subtitle revealed, dissolve starts) in seconds."""
    typed = INTRO_TYPE_START + INTRO_TYPE
    revealed = typed + INTRO_REVEAL
    return typed, revealed, revealed + INTRO_HOLD


def _typed(text, t):
    """The part of ``text`` typed in by ``t`` (from INTRO_TYPE_START, over
    INTRO_TYPE seconds)."""
    u = (t - INTRO_TYPE_START) / INTRO_TYPE
    return text[: max(0, min(len(text), math.ceil(u * len(text))))]


def _reveal(t):
    """0→1 fade-in progress of the subtitle and context line at ``t``."""
    typed, _, _ = _intro_marks()
    if INTRO_REVEAL <= 0:
        return 1.0 if t >= typed else 0.0
    return max(0.0, min(1.0, (t - typed) / INTRO_REVEAL))


def _centered(text, width, style="", full=None):
    """``text`` padded to sit centred in ``width``. ``full`` is the finished
    string, so a line that is still typing in stays anchored where it ends."""
    anchor = full if full is not None else text
    pad = max(0, (width - len(anchor)) // 2)
    text = text[: max(0, width - pad)]
    return " " * pad + (f"{style}{text}\x1b[0m" if style and text else text)


def _dissolve_mask(rows, cols, seed=7):
    """A fixed random threshold per cell; a cell vanishes once the dissolve
    progress passes its threshold, so the frame breaks up evenly."""
    import random
    rnd = random.Random(seed)
    return [[rnd.random() for _ in range(cols)] for _ in range(rows)]


def _dissolve_levels(levels, mask, p):
    if p <= 0:
        return levels
    return [[v if mask[y][x] >= p else 0 for x, v in enumerate(row)]
            for y, row in enumerate(levels)]


def _dissolve_text(text, mask_row, p):
    if p <= 0:
        return text
    return "".join(c if mask_row[i % len(mask_row)] >= p else " " for i, c in enumerate(text))


def _printable(text):
    """``text`` with C0/C1 control characters (ESC, newlines, ...) removed, so a
    path can't inject escape sequences into the raw ANSI frame."""
    return "".join(c for c in text if not (ord(c) < 0x20 or 0x7F <= ord(c) < 0xA0))


def play_intro(theme=DEFAULT_THEME, stream=None, stdin=None, truecolor=None, context=""):
    """Spin the logo once and settle on the front view while the welcome line
    types in underneath, hold, then dissolve into a blank screen and return.

    ``context`` is an optional muted line under the subtitle (e.g. the branch
    and checkout path). Any key jumps straight to the dissolve; Ctrl-C
    propagates so startup aborts as usual. Draws on the alternate screen; on a
    normal finish the main screen is cleared in the same write that leaves it,
    so the shell's old output never flashes up before startup repaints.

    Returns whether it played: on a terminal without colour support or too
    small to read it, it draws nothing and returns False.
    """
    out = stream or sys.stdout
    inp = stdin or sys.stdin
    has_color, truecolor = _color_support(truecolor)
    ts = shutil.get_terminal_size((80, 24))
    cols, lines = ts.columns, ts.lines
    if not can_animate(has_color, cols, lines):
        return False
    context = _printable(context)
    colors = palette(theme, truecolor)
    title_style = "\x1b[1m" + colors[EDGE]
    sub_style = colors[EDGE - 2]
    ctx_style = "\x1b[2m"

    has_ctx = bool(context)
    text_rows = 3 + (2 if has_ctx else 0)      # gap, title, subtitle [, gap, context]
    logo_rows = max(4, min(lines - text_rows - 2, 28))
    renderer = LogoRenderer(cols, logo_rows)
    top = max(0, (lines - logo_rows - text_rows) // 2)
    mask = _dissolve_mask(logo_rows + text_rows, cols)

    # cbreak so a keypress can skip without waiting for Enter. Windows has no
    # termios; there msvcrt reads console keypresses directly.
    fd, saved, msvcrt = None, None, None
    try:
        import termios
        import tty
    except ImportError:
        termios = None
        try:
            import msvcrt
        except ImportError:
            msvcrt = None
        if msvcrt is not None and not _isatty(inp):
            msvcrt = None
    if termios is not None:
        try:
            fd = inp.fileno()
            saved = termios.tcgetattr(fd)
            tty.setcbreak(fd)
        except (termios.error, AttributeError, OSError, ValueError):
            # stdin isn't a real tty: just don't offer skip.
            fd, saved = None, None

    def key_pressed(timeout):
        if fd is not None:
            import select
            ready, _, _ = select.select([fd], [], [], timeout)
            if ready:
                os.read(fd, 1024)   # swallow it so it doesn't leak into a prompt
                return True
            return False
        if msvcrt is not None:
            end = time.monotonic() + timeout
            while True:
                if msvcrt.kbhit():
                    while msvcrt.kbhit():   # swallow it (and any escape sequence)
                        msvcrt.getwch()
                    return True
                left = end - time.monotonic()
                if left <= 0:
                    return False
                time.sleep(min(0.01, left))
        time.sleep(timeout)
        return False

    def frame(t, p):
        tilt, spin = _intro_pose(t)
        body = render_text(_dissolve_levels(renderer.levels(tilt, spin), mask, p),
                           colors).split("\n")
        # The subtitle and context fade in through the same mask the dissolve
        # uses, run backwards: a cell appears once the reveal passes it.
        q = max(p, 1.0 - _reveal(t))
        title = _typed(INTRO_TITLE, t)
        caret = "\x1b[0m" + colors[EDGE] + "▌" if 0 < len(title) < len(INTRO_TITLE) else ""
        base = logo_rows
        text = ["",
                _centered(_dissolve_text(title, mask[base + 1], p), cols, title_style,
                          INTRO_TITLE) + caret,
                _centered(_dissolve_text(INTRO_SUBTITLE, mask[base + 2], q), cols, sub_style)]
        if has_ctx:
            text += ["", _centered(_dissolve_text(context, mask[base + 4], q), cols, ctx_style)]
        return [""] * top + body + text

    out.write("\x1b[?1049h\x1b[?25l\x1b[2J")
    fps = 30.0
    period = 1.0 / fps
    finished = False
    t0 = time.monotonic()
    dissolve_at = None   # time the dissolve started (set by the timeline or a key)
    try:
        while True:
            t = time.monotonic() - t0
            if dissolve_at is None and t >= _intro_marks()[2]:
                dissolve_at = t
            p = 0.0 if dissolve_at is None else min(1.0, (t - dissolve_at) / INTRO_DISSOLVE)
            screen = frame(t, p)
            out.write("\x1b[H" + "\x1b[K\n".join(screen[:lines]) + "\x1b[K\x1b[J")
            out.flush()
            if p >= 1.0:
                finished = True
                break
            if key_pressed(max(0.0, period - (time.monotonic() - t0) % period)) \
                    and dissolve_at is None:
                # Skip: snap to the finished frame and dissolve from there.
                t0 -= max(0.0, _intro_marks()[1] - t)
                dissolve_at = time.monotonic() - t0
    finally:
        # Normal finish: clear the main screen in the same write that leaves the
        # alternate one, so nothing old flashes before the stepper paints.
        out.write("\x1b[0m\x1b[?25h\x1b[?1049l" + ("\x1b[2J\x1b[H" if finished else ""))
        out.flush()
        if saved is not None:
            import termios
            termios.tcsetattr(fd, termios.TCSADRAIN, saved)
    return True


def _isatty(stream):
    try:
        return stream.isatty()
    except (AttributeError, ValueError):
        return False
