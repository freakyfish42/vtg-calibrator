#!/usr/bin/env python3
"""VTG Calibrator - guided CRT calibration with an Extron VTG 400D and a ColorMunki Display.

The laptop drives the VTG over RS-232 (Extron SIS) and reads the meter with
ArgyllCMS spotread. You turn the knobs on the TV; this tells you which ones.

Run:   python vtgcal.py            (menu)
       python vtgcal.py --demo     (no hardware, simulated TV - to try the screens)
"""
import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
DEMO = False

# VTG pattern numbers (from the VTG 400D manual; check them with "Test connection")
PAT_PLUGE = 9
PAT_BARS = 13
PAT_WINDOW = 16   # window, variable level - used for all measurements (avoids the CRT brightness limiter)

# VTG colour channel values (R=4, G=2, B=1)
CH = {"white": 7, "red": 4, "green": 2, "blue": 1, "cyan": 3, "magenta": 5, "yellow": 6}

D65 = (0.3127, 0.3290)
WHITE_POINTS = {"D65": D65, "D93": (0.2831, 0.2971)}
WP = D65            # target white of the active profile
REC709 = {"red": (0.640, 0.330), "green": (0.300, 0.600), "blue": (0.150, 0.060),
          "cyan": (0.225, 0.329), "magenta": (0.321, 0.154), "yellow": (0.419, 0.505)}




# ----------------------------------------------------------------- colour maths

def xyz_to_xy(X, Y, Z):
    s = X + Y + Z
    return (X / s, Y / s) if s > 0 else D65


def _rgb(X, Y, Z):
    return (3.2404542 * X - 1.5371385 * Y - 0.4985314 * Z,
            -0.9692660 * X + 1.8760108 * Y + 0.0415560 * Z,
            0.0556434 * X - 0.2040259 * Y + 1.0572252 * Z)


def xyz_to_rgb_balance(X, Y, Z):
    """R/G/B of a grey relative to the target white (WP), as % of their average. Perfect grey = 100/100/100."""
    rgb = _rgb(X, Y, Z)
    ref = _rgb(*xyY_to_XYZ(WP[0], WP[1], max(Y, 1e-9)))
    q = [c / t for c, t in zip(rgb, ref)]
    avg = sum(q) / 3 or 1e-9
    return tuple(100 * v / avg for v in q)


def xyz_to_lab(X, Y, Z, Yw):
    Xn, Yn, Zn = xyY_to_XYZ(WP[0], WP[1], Yw)

    def f(t):
        return t ** (1 / 3) if t > (6 / 29) ** 3 else t / (3 * (6 / 29) ** 2) + 4 / 29
    fx, fy, fz = f(X / Xn), f(Y / Yn), f(Z / Zn)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def xyY_to_XYZ(x, y, Y):
    return (x * Y / y, Y, (1 - x - y) * Y / y)


def de2000(lab1, lab2):
    L1, a1, b1 = lab1
    L2, a2, b2 = lab2
    C1, C2 = math.hypot(a1, b1), math.hypot(a2, b2)
    Cb = (C1 + C2) / 2
    G = 0.5 * (1 - math.sqrt(Cb ** 7 / (Cb ** 7 + 25 ** 7)))
    a1p, a2p = (1 + G) * a1, (1 + G) * a2
    C1p, C2p = math.hypot(a1p, b1), math.hypot(a2p, b2)
    h1p = math.degrees(math.atan2(b1, a1p)) % 360
    h2p = math.degrees(math.atan2(b2, a2p)) % 360
    dLp, dCp = L2 - L1, C2p - C1p
    if C1p * C2p == 0:
        dhp = 0.0
    else:
        dhp = h2p - h1p
        if dhp > 180:
            dhp -= 360
        elif dhp < -180:
            dhp += 360
    dHp = 2 * math.sqrt(C1p * C2p) * math.sin(math.radians(dhp / 2))
    Lbp, Cbp = (L1 + L2) / 2, (C1p + C2p) / 2
    if C1p * C2p == 0:
        hbp = h1p + h2p
    elif abs(h1p - h2p) > 180:
        hbp = (h1p + h2p + 360) / 2 if h1p + h2p < 360 else (h1p + h2p - 360) / 2
    else:
        hbp = (h1p + h2p) / 2
    T = (1 - 0.17 * math.cos(math.radians(hbp - 30)) + 0.24 * math.cos(math.radians(2 * hbp))
         + 0.32 * math.cos(math.radians(3 * hbp + 6)) - 0.20 * math.cos(math.radians(4 * hbp - 63)))
    dtheta = 30 * math.exp(-(((hbp - 275) / 25) ** 2))
    Rc = 2 * math.sqrt(Cbp ** 7 / (Cbp ** 7 + 25 ** 7))
    Sl = 1 + 0.015 * (Lbp - 50) ** 2 / math.sqrt(20 + (Lbp - 50) ** 2)
    Sc = 1 + 0.045 * Cbp
    Sh = 1 + 0.015 * Cbp * T
    Rt = -math.sin(math.radians(2 * dtheta)) * Rc
    return math.sqrt((dLp / Sl) ** 2 + (dCp / Sc) ** 2 + (dHp / Sh) ** 2 + Rt * (dCp / Sc) * (dHp / Sh))


def grey_de(XYZ, Yw):
    """Colour error of a grey vs the target white at the same luminance (white-balance error only)."""
    ref = xyY_to_XYZ(WP[0], WP[1], XYZ[1])
    return de2000(xyz_to_lab(*ref, Yw), xyz_to_lab(*XYZ, Yw))


def bar(pct, width=30):
    """Text bar centred on 100%: each char = 1%."""
    off = max(-width // 2, min(width // 2, round(pct - 100)))
    mid = width // 2
    cells = [" "] * (width + 1)
    cells[mid] = "|"
    lo, hi = sorted((mid, mid + off))
    for i in range(lo, hi + 1):
        if i != mid:
            cells[i] = "#"
    return "[" + "".join(cells) + "]"


# ----------------------------------------------------------------- VTG over RS-232

class VTGError(Exception):
    pass


SIS_ERRORS = {"E05": "VTG is powered off", "E07": "no such test pattern", "E08": "no such scan rate",
              "E10": "invalid command", "E11": "invalid preset", "E13": "value out of range",
              "E23": "checksum error"}


class VTG:
    def __init__(self, port):
        import serial  # pip install pyserial
        self.ser = serial.Serial(port, 9600, bytesize=8, parity="N", stopbits=1, timeout=1.5)
        time.sleep(0.2)
        self.ser.reset_input_buffer()

    def cmd(self, text):
        import serial
        try:
            return self._cmd(text)
        except serial.SerialException as e:
            raise VTGError(f"Serial port problem ({e}). Is the USB-serial adapter still plugged in?")

    def _cmd(self, text):
        self.ser.reset_input_buffer()
        self.ser.write(text.encode("ascii"))
        deadline = time.time() + 2.5
        while time.time() < deadline:
            line = self.ser.readline().decode("ascii", "replace").strip()
            if not line:
                continue
            if re.fullmatch(r"E\d\d", line):
                raise VTGError(f"VTG said {line} ({SIS_ERRORS.get(line, 'error')}) to command {text!r}")
            return line
        raise VTGError(f"No answer from the VTG to {text!r}. Check the COM port, cable, and that the VTG is on.")

    def setup(self, sync="RGBS"):
        """Settings that matter for measuring: no screensaver, no autosequence, no on-screen text, sync type."""
        code = {"RGBHV": 1, "RGBS": 2, "RGSB": 3, "RSGSBS": 4}.get(sync.upper().replace("-", ""), 2)
        for c in ("0*1#", "0*11#", "0*18#", f"{code}*13#"):
            try:
                self.cmd(c)
            except VTGError as e:
                print("  (warning)", e)

    @staticmethod
    def _number(reply):
        nums = re.findall(r"\d+", reply)
        if not nums:
            raise VTGError(f"Unexpected answer from the VTG: {reply!r}")
        return int(nums[-1])

    def pattern_number(self):
        return self._number(self.cmd("J"))

    def goto_pattern(self, n):
        cur = self.pattern_number()
        for _ in range(60):
            if cur == n:
                return
            reply = self.cmd("+J" if n > cur else "-J")
            cur = self._number(reply)
        raise VTGError(f"Could not step to pattern {n} (stuck on {cur}).")

    def level(self, pct):
        self.cmd(f"{int(pct)}*15#")

    def channels(self, value):
        self.cmd(f"{int(value)}*10#")

    def show(self, pct, colour="white"):
        self.goto_pattern(PAT_WINDOW)
        self.channels(CH[colour])
        self.level(pct)
        time.sleep(0.6)  # let the CRT settle

    def info(self):
        out = {}
        for name, c in (("summary", "I"), ("part number", "N"), ("firmware", "Q"),
                        ("scan rate", "="), ("pattern", "J"), ("pattern count", "52#")):
            try:
                out[name] = self.cmd(c)
            except VTGError as e:
                out[name] = f"?? {e}"
        return out


# ----------------------------------------------------------------- meter via ArgyllCMS spotread

def apply_matrix(XYZ, M):
    if not M:
        return XYZ
    return tuple(max(0.0, sum(M[i][j] * XYZ[j] for j in range(3))) for i in range(3))


class NoVTG:
    """Stand-in when the VTG isn't connected: only screens that don't need it work."""
    def __getattr__(self, name):
        def missing(*a, **k):
            raise VTGError("The VTG isn't connected in this session (restart the program with it plugged in).")
        return missing

    def setup(self, sync="RGBS"):
        pass


class Meter:
    def __init__(self, spotread, display_type):
        self.exe, self.dtype = spotread, display_type
        self.ccss = ""            # optional spectral correction file for this set's phosphors (set per profile)
        self.matrix = None        # optional 3x3 XYZ correction from "Meter correction from phosphors"
        self.last_output = ""

    def read(self):
        cmd = [self.exe, "-O"]
        if self.dtype:
            cmd += ["-y", self.dtype]
        if self.ccss:
            if not os.path.exists(self.ccss):
                raise RuntimeError(f"Correction file not found: {self.ccss} (Settings -> ccss)")
            cmd += ["-X", self.ccss]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=90, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise RuntimeError("spotread took over 90 s. Is HCFR closed (only one program can use the meter)?")
        except OSError as e:
            raise RuntimeError(f"Could not run spotread ({self.exe}): {e}. Fix the path under Settings.")
        self.last_output = p.stdout + p.stderr
        m = re.search(r"XYZ:\s*([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)", self.last_output)
        if not m:
            raise RuntimeError("No reading from spotread. Its output was:\n" + self.last_output)
        return apply_matrix(tuple(max(0.0, float(v)) for v in m.groups()), self.matrix)

    def display_types(self):
        """The -y choices this meter offers (built-in and installed corrections), from spotread's help."""
        try:
            p = subprocess.run([self.exe, "-?"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            return []
        out, grab = [], False
        for line in (p.stdout + p.stderr).splitlines():
            if re.match(r"\s*-y\b", line):
                grab = True
                continue
            if grab:
                if re.match(r"\s*-\w", line):
                    break
                if line.strip():
                    out.append(line.rstrip())
        return out


# ----------------------------------------------------------------- demo mode (no hardware)

class FakeTV:
    """A slightly mis-adjusted CRT for --demo. Its service 'knobs' respond like a real set would."""
    def __init__(self):
        self.pct, self.colour = 100, "white"
        self.knobs = {k: 0 for k in ("rc", "gc", "bc", "rd", "gd", "bd", "c", "chroma", "phase")}

    def light(self):
        import random
        prim = {"r": (0.635, 0.340), "g": (0.305, 0.595), "b": (0.155, 0.070)}
        Ywhite = {"r": 21.3, "g": 71.5, "b": 7.2}
        gain = {"r": 0.95 * (1 + 0.012 * self.knobs["rd"]), "g": 1.0 * (1 + 0.012 * self.knobs["gd"]),
                "b": 1.07 * (1 + 0.012 * self.knobs["bd"])}
        cut = {"r": 0.012 + 0.003 * self.knobs["rc"], "g": 0.0 + 0.003 * self.knobs["gc"],
               "b": -0.010 + 0.003 * self.knobs["bc"]}
        contrast = 0.85 * (1 + 0.03 * self.knobs["c"])
        X = Y = Z = 0.0
        if self.colour.startswith("bar:"):
            # 75% SMPTE bar through a decoder whose chroma gain/phase are off
            bar_rgb = {"grey": (1, 1, 1), "yellow": (1, 1, 0), "cyan": (0, 1, 1), "green": (0, 1, 0),
                       "magenta": (1, 0, 1), "red": (1, 0, 0), "blue": (0, 0, 1)}[self.colour[4:]]
            r, g, b = (0.75 * c for c in bar_rgb)
            yy = 0.299 * r + 0.587 * g + 0.114 * b
            u, v = 0.492 * (b - yy), 0.877 * (r - yy)
            cg = 1.08 + 0.02 * self.knobs["chroma"]
            ang = math.radians(4 - 1.5 * self.knobs["phase"])
            u, v = cg * (u * math.cos(ang) - v * math.sin(ang)), cg * (u * math.sin(ang) + v * math.cos(ang))
            sig = {"r": yy + v / 0.877, "b": yy + u / 0.492}
            sig["g"] = (yy - 0.299 * sig["r"] - 0.114 * sig["b"]) / 0.587
            levels = {k: min(1.1, max(0.0, sig[k])) for k in "rgb"}
        else:
            levels = {k: (self.pct / 100 if CH[self.colour] & bit else None)
                      for k, bit in (("r", 4), ("g", 2), ("b", 1))}
        for k in "rgb":
            if levels[k] is None:
                continue
            v = max(0.0, levels[k] + cut[k])
            y = contrast * Ywhite[k] * gain[k] * v ** 2.5 * (1 + random.uniform(-0.003, 0.003))
            px, py = prim[k]
            X += px * y / py
            Y += y
            Z += (1 - px - py) * y / py
        return (X + 0.02, Y + 0.02, Z + 0.025)


class FakeVTG:
    def __init__(self, tv):
        self.tv, self.pat = tv, PAT_WINDOW

    def setup(self, sync="RGBS"):
        pass

    def goto_pattern(self, n):
        self.pat = n

    def show(self, pct, colour="white"):
        self.tv.pct, self.tv.colour = pct, colour

    def channels(self, value):
        pass

    def show_bar(self, name):      # demo only: the meter "moves" to a colour bar
        self.tv.colour = "bar:" + name

    def info(self):
        return {"summary": "DEMO", "part number": "60-564-02", "scan rate": "Rte 1*7", "pattern": "16"}


class FakeMeter:
    def __init__(self, tv):
        self.tv = tv

    ccss = ""
    matrix = None

    def read(self):
        time.sleep(0.3)
        return apply_matrix(self.tv.light(), self.matrix)

    def display_types(self):
        return ["    n Non-refresh (Generic) [demo]", "    r Refresh (Generic) [demo]"]


# ----------------------------------------------------------------- screens

INPUT_CLOSED = False


def ask(prompt):
    global INPUT_CLOSED
    try:
        return input(prompt)
    except EOFError:
        if INPUT_CLOSED:            # input is gone (piped run ended): leave the screen instead of looping
            raise KeyboardInterrupt
        INPUT_CLOSED = True
        return ""


def wait_enter(msg="Press Enter to continue..."):
    ask(msg)


def screen_test(vtg, meter, cfg):
    print("\n== Test connection ==")
    for k, v in vtg.info().items():
        print(f"  VTG {k:14s}: {v}")
    print("\n  Stepping to the variable window pattern (16) at 100% white...")
    vtg.setup(cfg["sync"])
    vtg.show(100)
    print("  The TV should now show a white box in the middle of a black screen.")
    print("\n  Reading the meter (put it on the white box)...")
    XYZ = meter.read()
    x, y = xyz_to_xy(*XYZ)
    print(f"  OK: Y = {XYZ[1]:.2f} cd/m2   x = {x:.4f}  y = {y:.4f}")
    types = meter.display_types()
    if types:
        print("\n  Display types your meter offers (Settings -> display_type uses the letter):")
        for t in types:
            print("  " + t)
        print("  For a CRT use the refresh/CRT type. If an entry mentions CRT, prefer it -"
              " or set a CRT .ccss file under Settings -> ccss.")
    print("\n  If the TV shows something other than a white box, tell Claude what it shows.")


def screen_black(vtg, meter, cfg):
    print("\n== Step 1: Black level (Brightness) ==")
    vtg.goto_pattern(PAT_PLUGE)
    vtg.channels(CH["white"])     # a report stopped half-way can leave e.g. red-only output on
    print("""  The TV shows PLUGE: three thin bars on black (-2%, +2%, +4%).
  Turn the room lights off. Then on the TV:
   1. Raise Brightness until all three bars are visible.
   2. Lower it until the left (-2%) bar disappears into the black,
      but the +2% bar is still just visible.
  If the -2% bar never disappears, try the other 480i rate on the VTG
  ("NTSC 0 IRE (JPN)" vs "NTSC") and use the one where black is truly black.""")
    wait_enter()


# ----------------------------------------------------------------- adjustment engine
#
# How suggestions are made:
#  * The error is measured as R/G and B/G at a dark and a bright grey: 4 numbers.
#  * Each control the set has (any of R/G/B cutoff and R/G/B drive - the profile says
#    which, e.g. B&O: BLACK OFFSET R and G + R-DR and B-DR) has a column in a 4xN
#    "response matrix": how many % one step moves each of the 4 numbers.
#  * It starts as a physics-based guess (a cutoff/offset step moves the dark grey
#    hi/lo times more than the bright one; a drive step moves both equally) and is
#    corrected after EVERY change you make: an exact least-squares fit once enough
#    different changes have been made, a Broyden update before that. So suggestions
#    become exact step counts for each set. The learned matrix is saved per profile.
#  * All controls are solved together, so one round fixes dark and bright at once.
#  * Changes smaller than the meter's noise or than one step are not suggested.

ALL_KEYS = ("rc", "gc", "bc", "rd", "gd", "bd")
DEFAULT_NAMES = {"rc": "Red cutoff", "gc": "Green cutoff", "bc": "Blue cutoff",
                 "rd": "Red drive", "gd": "Green drive", "bd": "Blue drive", "c": "Contrast"}


def nm(cfg, k):
    return cfg.get("names", {}).get(k) or DEFAULT_NAMES[k]


def parse_changes(text, current):
    """'rc 35 bd+2 rd=-3' -> new absolute values. Signed numbers are relative, '=' forces absolute."""
    new = dict(current)
    for key, eq, num in re.findall(r"\b(rc|gc|bc|rd|gd|bd|c)\s*(=)?\s*([+-]?\d+)", text.lower()):
        v = int(num)
        if num[0] in "+-" and not eq:
            v = (new.get(key) or 0) + v
        new[key] = v
    return new


def lin_solve(A, b):
    """Gaussian elimination with partial pivoting; returns None if singular."""
    n = len(A)
    M = [list(map(float, A[i])) + [float(b[i])] for i in range(n)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(M[r][c]))
        if abs(M[p][c]) < 1e-12:
            return None
        M[c], M[p] = M[p], M[c]
        for r in range(n):
            if r != c:
                f = M[r][c] / M[c][c]
                M[r] = [x - f * y for x, y in zip(M[r], M[c])]
    return [M[i][n] / M[i][i] for i in range(n)]


def prior_column(key, a):
    """Effect of +1 step on [R/G dark, B/G dark, R/G bright, B/G bright] in %. a = lo/hi."""
    ch, kind = key[0], key[1]
    lvl = (1.0, a) if kind == "c" else (1.0, 1.0)
    v = {"r": (1, 0), "g": (-1, -1), "b": (0, 1)}[ch]
    return [v[0] * lvl[0], v[1] * lvl[0], v[0] * lvl[1], v[1] * lvl[1]]


def parse_limits(cfg):
    out = {}
    for key, lo_, hi_ in re.findall(r"(rc|gc|bc|rd|gd|bd|c)\s*[:=]\s*(-?\d+)\s*-\s*(-?\d+)", str(cfg.get("limits", ""))):
        out[key] = (int(lo_), int(hi_))
    return out


def plan_steps(J, e, keys, vals, limits, scale):
    """Least-squares steps; a control that would pass its limit is parked at the limit and the rest re-solved."""
    fixed = {}
    for _ in range(len(keys) + 1):
        free = [k for k in keys if k not in fixed]
        e2 = [e[i] + sum(J[i][keys.index(k)] * s for k, s in fixed.items()) for i in range(4)]
        sub = [[J[i][keys.index(k)] for k in free] for i in range(4)]
        u = dict(zip(free, least_squares_step(sub, e2))) if free else {}
        u = {k: v * scale.get(k, 1.0) for k, v in u.items()}
        over = [k for k, v in u.items() if k in limits and not limits[k][0] <= vals[k] + round(v) <= limits[k][1]]
        if not over:
            u.update(fixed)
            return [u.get(k, 0.0) for k in keys], sorted(fixed)
        for k in over:
            lo_, hi_ = limits[k]
            fixed[k] = max(lo_, min(hi_, vals[k] + round(u[k]))) - vals[k]
    return [fixed.get(k, 0.0) for k in keys], sorted(fixed)


def least_squares_step(J, e, reg=1e-3):
    """u minimising |e + J u|^2 + reg*|u|^2 (J is 4 x n)."""
    n = len(J[0])
    JtJ = [[sum(J[k][i] * J[k][j] for k in range(4)) for j in range(n)] for i in range(n)]
    tr = sum(JtJ[i][i] for i in range(n)) / n or 1.0
    for i in range(n):
        JtJ[i][i] += reg * tr
    rhs = [-sum(J[k][i] * e[k] for k in range(4)) for i in range(n)]
    return lin_solve(JtJ, rhs) or [0.0] * n


def fit_J(history, keys, J):
    """Exact least-squares J from recent changes once they span all controls; else Broyden on J."""
    h = history[-10:]
    n = len(keys)
    U = [[du.get(k, 0) for k in keys] for du, _ in h]
    UtU = [[sum(u[i] * u[j] for u in U) for j in range(n)] for i in range(n)]
    newJ = []
    if len(h) >= n:
        for row in range(4):
            sol = lin_solve(UtU, [sum(u[i] * de[row] for u, (_, de) in zip(U, h)) for i in range(n)])
            if sol is None:
                break
            newJ.append(sol)
        else:
            # sanity: each control must still move its own colour in the expected direction
            if all(abs(c) < 50 for r in newJ for c in r):
                return newJ, True
    du, de = h[-1]
    u = [du.get(k, 0) for k in keys]
    nn = sum(x * x for x in u)
    if nn == 0:
        return J, False
    r = [de[i] - sum(J[i][j] * u[j] for j in range(n)) for i in range(4)]
    return [[J[i][j] + r[i] * u[j] / nn for j in range(n)] for i in range(4)], False


def measure_balance(vtg, meter, pct, repeats=1):
    rs, bs, ys = [], [], []
    for _ in range(repeats):
        vtg.show(pct)
        XYZ = meter.read()
        r, g, b = xyz_to_rgb_balance(*XYZ)
        if XYZ[1] <= 0.01 or g <= 0:
            raise RuntimeError(f"The {pct}% grey reads as black (Y {XYZ[1]:.3f}). Is the meter on the white box?")
        rs.append(100 * r / g - 100)
        bs.append(100 * b / g - 100)
        ys.append(XYZ[1])
    return sum(rs) / len(rs), sum(bs) / len(bs), sum(ys) / len(ys), rs, bs


def ask_values(cfg, keys):
    vals = cfg.setdefault("values", {})
    missing = [k for k in keys if vals.get(k) is None]
    if not missing:
        return
    print("\n  Type the CURRENT values shown in the TV menu (they are saved as a backup).")
    for k in missing:
        while True:
            v = ask(f"    {nm(cfg, k)}: ").strip()
            if re.fullmatch(r"-?\d+", v):
                vals[k] = int(v)
                break
            print("    (a whole number please)")
    orig = cfg.setdefault("original_values", {})
    for k in keys:
        orig.setdefault(k, vals[k])
    orig.setdefault("saved", datetime.now().strftime("%Y-%m-%d %H:%M"))
    save_config(cfg)


def apply_demo(cfg, old, new):
    tv = cfg.get("_demo_tv")
    if tv:
        for k in new:
            if k in old and new[k] != old[k]:
                tv.knobs[k] += new[k] - old[k]


SMPTE_C = {"red": (0.630, 0.340), "green": (0.310, 0.595), "blue": (0.155, 0.070)}
PHOSPHORS = {"SMPTE-C": SMPTE_C,
             "EBU": {"red": (0.640, 0.330), "green": (0.290, 0.600), "blue": (0.150, 0.060)},
             "Rec.709": {"red": (0.640, 0.330), "green": (0.300, 0.600), "blue": (0.150, 0.060)}}


def mat_inv(M):
    cols = [lin_solve(M, [1.0 if i == k else 0.0 for i in range(3)]) for k in range(3)]
    if any(c is None for c in cols):
        return None
    return [[cols[k][i] for k in range(3)] for i in range(3)]


def mat_mul(A, B):
    return [[sum(A[i][k] * B[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def screen_meter_correction(vtg, meter, cfg):
    """Correct the ColorMunki for CRT phosphors: measured R/G/B are mapped onto known phosphor colours,
    keeping each colour's measured brightness. White and greys follow automatically."""
    print("\n== Meter correction from phosphors ==")
    others = [p for p in list_profiles() if p.get("meter_matrix") and p["_slug"] != cfg["_slug"]]
    print("""  Best made once on your most trusted set (e.g. the BVM), then copied to the others
  with the same kind of tube. Meter on the screen centre; the set warmed up.""")
    if others:
        for i, p in enumerate(others, 1):
            print(f"   {i}. copy the correction from '{p['name']}' ({p.get('meter_matrix_info', {}).get('phosphors', '?')})")
        a = ask("  Number to copy, or Enter to measure on THIS set: ").strip()
        if a.isdigit() and 1 <= int(a) <= len(others):
            src = others[int(a) - 1]
            cfg["meter_matrix"] = src["meter_matrix"]
            cfg["meter_matrix_info"] = dict(src.get("meter_matrix_info", {}), copied_from=src["name"])
            save_config(cfg)
            meter.matrix = cfg["meter_matrix"]
            print(f"  Copied. Readings on this set are now corrected the same way as on '{src['name']}'.")
            return
    old = meter.matrix
    meter.matrix = None                      # measure raw
    try:
        raw = {}
        for colour in ("red", "green", "blue", "white"):
            print(f"  measuring {colour}...")
            vtg.show(100, colour)
            raw[colour] = meter.read()
        vtg.show(100)
    finally:
        meter.matrix = old
    mxy = {c: xyz_to_xy(*raw[c]) for c in raw}
    print("\n  Meter reads (uncorrected):")
    for c in ("red", "green", "blue", "white"):
        print(f"    {c:6s} x {mxy[c][0]:.4f}  y {mxy[c][1]:.4f}   Y {raw[c][1]:.2f}")
    dist = {name: sum(math.hypot(mxy[c][0] - ref[c][0], mxy[c][1] - ref[c][1]) for c in ("red", "green", "blue"))
            for name, ref in PHOSPHORS.items()}
    best = min(dist, key=dist.get)
    print("\n  Closest phosphor standard: " + ", ".join(f"{n} {d:.3f}" for n, d in sorted(dist.items(), key=lambda t: t[1])))
    a = ask(f"  Use which? Enter = {best} | SMPTE-C / EBU / Rec.709 | or type r,g,b x/y e.g. "
            "'0.63 0.34 0.31 0.595 0.155 0.07': ").strip()
    if not a:
        name, ref = best, PHOSPHORS[best]
    elif a.upper().replace(" ", "") in {k.upper(): 0 for k in PHOSPHORS}:
        name = next(k for k in PHOSPHORS if k.upper() == a.upper().replace(" ", ""))
        ref = PHOSPHORS[name]
    else:
        nums = [float(t) for t in re.findall(r"[0-9.]+", a)]
        if len(nums) != 6:
            print("  Need 6 numbers - nothing changed.")
            return
        name = "custom"
        ref = {"red": tuple(nums[0:2]), "green": tuple(nums[2:4]), "blue": tuple(nums[4:6])}
    shift = max(math.hypot(mxy[c][0] - ref[c][0], mxy[c][1] - ref[c][1]) for c in ("red", "green", "blue"))
    Mm = [[raw[c][i] for c in ("red", "green", "blue")] for i in range(3)]
    Mr = [[xyY_to_XYZ(ref[c][0], ref[c][1], raw[c][1])[i] for c in ("red", "green", "blue")] for i in range(3)]
    inv = mat_inv(Mm)
    if not inv:
        print("  Could not compute a correction (are the colour fields really red/green/blue?).")
        return
    C = mat_mul(Mr, inv)
    wc = apply_matrix(raw["white"], C)
    wxy = xyz_to_xy(*wc)
    print(f"\n  Largest primary correction: {shift:.4f} in x/y"
          + ("   (large - check that the set really has these phosphors)" if shift > 0.02 else ""))
    print(f"  White: meter said x {mxy['white'][0]:.4f} y {mxy['white'][1]:.4f}  ->  corrected x {wxy[0]:.4f} y {wxy[1]:.4f}")
    chk = ask("  Cross-check: if this set's white is trusted (e.g. BVM factory D65/D93), type D65 or D93 (Enter = skip): ").strip().upper()
    if chk in WHITE_POINTS:
        t = WHITE_POINTS[chk]
        d = math.hypot(wxy[0] - t[0], wxy[1] - t[1])
        d0 = math.hypot(mxy["white"][0] - t[0], mxy["white"][1] - t[1])
        verdict = (f"the set's white is far from {chk} either way, so it isn't sitting at {chk} right now - "
                   f"this check can't judge the correction (select the set's {chk} preset, or skip)"
                   if min(d, d0) > 0.01 else
                   "they agree - the correction and the set's white confirm each other" if d < 0.003 else
                   "corrected reading is closer to the trusted white - correction helps" if d < d0 else
                   "corrected reading moved AWAY from the trusted white - either the set's white has drifted, "
                   "or the phosphor guess is wrong; think twice before using it")
        print(f"  Distance to {chk}: uncorrected {d0:.4f}, corrected {d:.4f}  ->  {verdict}")
    if ask("  Save and use this correction for this set? (Y/n): ").strip().lower() == "n":
        print("  Not saved.")
        return
    cfg["meter_matrix"] = [[round(v, 6) for v in row] for row in C]
    cfg["meter_matrix_info"] = {"phosphors": name, "date": datetime.now().strftime("%Y-%m-%d %H:%M"),
                                "max_shift": round(shift, 4), "meter_white_xy": [round(v, 4) for v in mxy["white"]]}
    save_config(cfg)
    meter.matrix = cfg["meter_matrix"]
    print("  Saved. All readings for this set are corrected from now on. Copy it to similar sets from their"
          " profile (same menu item). Settings -> 'forget' does not remove it; run this again to replace it.")


def display_matrix(cfg):
    """XYZ -> linear R,G,B of this tube: from the primaries in its last report, else SMPTE-C phosphors."""
    prim = next((r["primaries"] for r in reversed(cfg.get("reports", [])) if r.get("primaries")), None)
    if prim and all(k in prim for k in ("red", "green", "blue")):
        cols = [prim["red"], prim["green"], prim["blue"]]
        src = "measured primaries from the last report"
    else:
        # scale SMPTE-C primaries so that R=G=B=1 gives the target white
        xyz = {k: xyY_to_XYZ(x, y, 1.0) for k, (x, y) in SMPTE_C.items()}
        M = [[xyz[k][i] for k in ("red", "green", "blue")] for i in range(3)]
        w = xyY_to_XYZ(WP[0], WP[1], 1.0)
        sc = lin_solve(M, w)
        cols = [[xyz[k][i] * sc[j] for i in range(3)] for j, k in enumerate(("red", "green", "blue"))]
        src = "typical CRT phosphors (run a Full report first for this set's own primaries)"
    M = [[cols[j][i] for j in range(3)] for i in range(3)]
    return M, src


def screen_chroma(vtg, meter, cfg):
    """Chroma (saturation) and Phase (hue) for composite / S-video / component inputs, blue-only method."""
    print("\n== Chroma and Phase (component / composite inputs) ==")
    print("""  Switch the TV to the input fed by the VTG's component, S-video or composite output
  (the VTG sends all of them at once). On the VTG front panel pick the SMPTE colour bars.
  You will hold the meter on 4 bars per round: grey, cyan, magenta and blue.
  Method: in the blue channel those 4 bars must be equally bright (the classic 'blue-only' check).
   - all colours brighter/dimmer than grey -> Chroma (saturation) is off
   - cyan and magenta different            -> Phase (hue) is off (NTSC; PAL sets usually have no Phase)""")
    vtg.goto_pattern(PAT_BARS)
    vtg.channels(CH["white"])
    M, src = display_matrix(cfg)
    print(f"  Using {src}.")
    gam = cfg["gamma"]
    knob = str(cfg.get("chroma", "numbers")).lower().startswith("knob")
    vals = cfg.setdefault("values", {})
    if not knob:
        for k, label in (("chroma", "Chroma (Colour)"), ("phase", "Phase (Hue/Tint)")):
            if vals.get(k) is None:
                v = ask(f"  Current {label} value (Enter if the set has none): ").strip()
                vals[k] = int(v) if re.fullmatch(r"-?\d+", v) else None
        save_config(cfg)
    k_c, k_p = cfg.get("chroma_k"), cfg.get("phase_k")
    prev = None
    for rnd in range(1, 9):
        lin = {}
        for bar_name in ("grey", "cyan", "magenta", "blue"):
            if hasattr(vtg, "show_bar"):
                vtg.show_bar(bar_name)
            else:
                ask(f"  Put the meter on the {bar_name.upper()} bar (top row), then Enter ")
            XYZ = meter.read()
            rgb = lin_solve(M, XYZ) or [0, 0, 0]
            lin[bar_name] = max(rgb[2], 1e-6)
        sig = {k: (v / lin["grey"]) ** (1 / gam) for k, v in lin.items()}   # blue signal relative to grey
        chroma_err = (sum(sig[k] for k in ("cyan", "magenta", "blue")) / 3 - 1) * 100
        phase_err = (sig["cyan"] - sig["magenta"]) * 100
        print(f"\n  Round {rnd}: blue channel  grey 100%  cyan {sig['cyan'] * 100:.1f}%  "
              f"magenta {sig['magenta'] * 100:.1f}%  blue {sig['blue'] * 100:.1f}%")
        print(f"   Chroma {chroma_err:+.1f}%   {bar(100 + chroma_err, 20)}")
        print(f"   Phase  {phase_err:+.1f}%   {bar(100 + phase_err, 20)}")
        if prev and not knob:
            (pc, pp, pvc, pvp) = prev
            if vals.get("chroma") is not None and vals["chroma"] != pvc and abs(chroma_err - pc) > 0.3:
                k_c = (chroma_err - pc) / (vals["chroma"] - pvc)
                cfg["chroma_k"] = k_c
            if vals.get("phase") is not None and vals["phase"] != pvp and abs(phase_err - pp) > 0.3:
                k_p = (phase_err - pp) / (vals["phase"] - pvp)
                cfg["phase_k"] = k_p
            save_config(cfg)
        tol = cfg["tolerance"] * 1.5

        def settled(err, k):    # within tolerance, or closer than half a step can improve
            return abs(err) <= tol or (not knob and k and abs(err) < abs(k) * 0.6)
        if settled(chroma_err, k_c) and settled(phase_err, k_p):
            print("\n  DONE - Chroma and Phase are as correct as this input's controls allow.")
            break
        tips, new = [], dict(vals)
        for key, err, k, name in (("chroma", chroma_err, k_c, "Chroma"), ("phase", phase_err, k_p, "Phase")):
            if settled(err, k):
                continue
            if knob or vals.get(key) is None:
                if key == "chroma":
                    tips.append(f"{name}: {'lower' if err > 0 else 'raise'} it ({abs(err):.1f}% off)")
                else:
                    tips.append(f"{name}: turn it until cyan and magenta match ({abs(err):.1f}% apart; "
                                "if it gets worse, turn the other way)")
                continue
            step = round(-err / k) if k else (-2 if err > 0 else 2)
            step = max(-6, min(6, step)) or (-1 if err > 0 else 1)
            new[key] = vals[key] + step
            how = f"learned {abs(k):.1f}%/step" if k else "first guess - it learns from this change"
            tips.append(f"{name} {vals[key]} -> {new[key]} ({step:+d})  ({how})")
        print("  " + "\n  ".join(tips))
        if knob:
            a = ask("  Adjust, then Enter to measure again (q = stop): ").strip().lower()
            if cfg.get("_demo_tv"):
                cfg["_demo_tv"].knobs["chroma"] -= chroma_err / 2 * 0.7
                cfg["_demo_tv"].knobs["phase"] -= phase_err / 3 * 0.7
        else:
            a = ask("  Enter = I set these | type what you set, e.g. 'chroma 30 phase -2' | q = stop: ").strip().lower()
            if a and a != "q":
                for key, num in re.findall(r"(chroma|phase)\s*=?\s*([+-]?\d+)", a):
                    new[key] = (vals[key] or 0) + int(num) if num[0] in "+-" else int(num)
            if a != "q":
                tv = cfg.get("_demo_tv")
                if tv:
                    for key in ("chroma", "phase"):
                        if new.get(key) is not None and vals.get(key) is not None:
                            tv.knobs[key] += new[key] - vals[key]
                prev = (chroma_err, phase_err, vals.get("chroma"), vals.get("phase"))
                vals.update(new)
                save_config(cfg)
        if a == "q":
            break
    if hasattr(vtg, "show_bar"):
        vtg.show(100)


def screen_probe(vtg, meter, cfg):
    """Pretend to be a Minolta CA-100 so a Sony BVM runs its own automatic white balance."""
    import ca100
    g = cfg["_global"]
    if cfg.get("_demo_tv") and not cfg.get("_demo_serial"):
        print("\n  BVM probe mode needs the real BVM and adapter - not available in demo mode.")
        return
    print("\n== BVM probe mode (CA-100 emulation) - EXPERIMENTAL ==")
    print("""  The laptop answers the BVM as if it were a Minolta CA-100 probe, using the ColorMunki.
  Cable (USB-serial adapter DB9 -> BVM OPTION Mini-DIN 8, from Sony's manual):
     DB9 pin 2 (RXD) <- DIN pin 6 (TXD)      DB9 pin 3 (TXD) -> DIN pin 8 (RXD)
     DB9 pin 5 (GND) -- DIN pin 4 (GND)      DB9 pin 8 (CTS) <- DIN pin 3 (RTS)
     DIN pin 7 is +5 V: leave it UNCONNECTED.
  On the BVM: COLOR TEMP ADJ -> PROBE -> PROBE: CA-100, set X/Y (or LOAD REF VALUE D65/D93),
  LOW LIGHT / HIGH LIGHT, put the ColorMunki on the screen centre, then START.
  Everything the BVM sends is logged; press Enter here to stop.""")
    if not g.get("probe_port"):
        g["probe_port"] = ask("  COM port of the adapter on the BVM (e.g. COM4): ").strip()
        save_global(g)
    if g["probe_port"] and g["probe_port"] == g.get("port") and not isinstance(vtg, NoVTG):
        print("  That port is the VTG's. Use a second adapter, or restart without the VTG (w at startup).")
        return
    log_path = os.path.join(HERE, f"probe-log-{datetime.now():%Y%m%d-%H%M%S}.txt")
    try:
        emu = ca100.CA100Emulator(g["probe_port"], meter, baud=int(g.get("probe_baud") or 9600),
                                  prefix=str(g.get("probe_prefix", "yes")).lower().startswith("y"),
                                  log_path=log_path, demo_serial=cfg.get("_demo_serial"))
    except Exception as e:
        raise RuntimeError(f"Could not open {g['probe_port']}: {e}")
    emu.run(stop_check=lambda: key_pressed() or cfg.get("_demo_stop", lambda: False)())
    print(f"\n  Stopped. Received {emu.stats['rx']} commands, sent {emu.stats['tx']} readings, "
          f"{emu.stats['unknown']} unknown commands.\n  Log: {log_path}")
    if emu.stats["rx"] == 0:
        print("  The BVM sent nothing: check the cable (TX/RX swapped?), the port, and that PROBE is set to CA-100.")


def screen_warmup(vtg, meter, cfg):
    """Measure white once a minute until it stops drifting."""
    print("\n== Warm-up monitor ==")
    print("  Measures the white box once a minute. 'Stable' = brightness within 0.5% and colour within\n"
          "  0.001 x/y over the last 5 minutes. Press Enter to stop early.")
    vtg.show(100)
    hist, t0 = [], time.time()
    while True:
        XYZ = meter.read()
        x, y = xyz_to_xy(*XYZ)
        hist.append((time.time() - t0, XYZ[1], x, y))
        recent = [h for h in hist if h[0] >= hist[-1][0] - 300]
        msg = "measuring..."
        if hist[-1][0] >= 300 and len(recent) >= 4:
            dY = (max(h[1] for h in recent) - min(h[1] for h in recent)) / max(XYZ[1], 1e-6) * 100
            dxy = max(max(h[2] for h in recent) - min(h[2] for h in recent),
                      max(h[3] for h in recent) - min(h[3] for h in recent))
            msg = f"drift last 5 min: {dY:.1f}% / {dxy:.4f}"
            if dY <= 0.5 and dxy <= 0.001:
                print(f"  {hist[-1][0] / 60:5.1f} min  Y {XYZ[1]:7.2f}  x {x:.4f} y {y:.4f}   {msg}")
                print("\n  STABLE - the set is warmed up. Start calibrating.")
                return
        print(f"  {hist[-1][0] / 60:5.1f} min  Y {XYZ[1]:7.2f}  x {x:.4f} y {y:.4f}   {msg}")
        end = time.time() + (2 if cfg.get("_demo_tv") else 60)
        while time.time() < end:
            if key_pressed():
                print("  stopped.")
                return
            time.sleep(0.2)
        if cfg.get("_demo_tv") and len(hist) >= 8:
            print("  (demo: stopping after 8 readings)")
            return


def screen_white(vtg, meter, cfg):
    print("\n== Step 2: Peak white (Contrast) ==")
    target = cfg["white_target"]
    print(f"""  Target {target} cd/m2 (change under Settings). Stop earlier if the white box
  blooms (grows/bends) or the picture size 'breathes' - that is the CRT's limit.""")
    ask_values(cfg, ["c"])
    vals = cfg["values"]
    prev = None
    while True:
        vtg.show(100)
        Y = meter.read()[1]
        print(f"\n  White: {Y:6.1f} cd/m2   (target {target})")
        if prev is not None and vals["c"] != prev[1] and abs(Y - prev[0]) > 0.3:
            k = (Y - prev[0]) / (vals["c"] - prev[1])
            if k > 0:
                cfg["contrast_k"] = k if not cfg.get("contrast_k") else 0.5 * cfg["contrast_k"] + 0.5 * k
                save_config(cfg)
        k = cfg.get("contrast_k")
        err = target - Y
        if abs(err) <= max(2.0, 0.02 * target):
            print("  On target. (q = done, Enter = measure again)")
            suggestion = vals["c"]
        else:
            steps = round(err / k) if k else (2 if err > 0 else -2)
            steps = steps or (1 if err > 0 else -1)
            lim = parse_limits(cfg).get("c")
            suggestion = max(lim[0], min(lim[1], vals["c"] + steps)) if lim else vals["c"] + steps
            steps = suggestion - vals["c"]
            if steps == 0:
                print(f"  Contrast is at its limit {lim} - the target can't be reached on this set.")
            how = f"(learned: {k:.1f} cd/m2 per step)" if k else "(first guess - it learns from this change)"
            print(f"  Suggest: Contrast {vals['c']} -> {suggestion} ({steps:+d})  {how}")
        while True:
            a = ask("  Enter = I set the suggestion | type the value you set (42, or +2 / -1) | q = done: ").strip().lower()
            if a.startswith("c"):
                a = a[1:].strip().lstrip("=").strip()
            if a in ("", "q") or re.fullmatch(r"[+-]?\d+", a):
                break
            print("  (a number, +/- steps, Enter or q please)")
        if a == "q":
            break
        if a == "":
            new = dict(vals, c=suggestion)
        elif a[0] in "+-":
            new = dict(vals, c=vals["c"] + int(a))
        else:
            new = dict(vals, c=int(a))
        apply_demo(cfg, vals, new)
        prev = (Y, vals["c"])
        vals.update(new)
        save_config(cfg)


def check_levels(cfg):
    lo, hi = cfg["low_level"], cfg["high_level"]
    if not 0 < lo < hi <= 100:
        raise RuntimeError(f"low_level ({lo}) must be below high_level ({hi}), both 1-100. Fix under Settings.")
    return lo, hi


def init_model(cfg, keys, a):
    """The response model J (4 errors x controls); restarted when the set of controls changes."""
    if cfg.get("J_keys") != keys:
        cfg["J"] = [[prior_column(k, a)[i] for k in keys] for i in range(4)]
        cfg["J_keys"], cfg["history"], cfg["J_exact"] = keys, [], False
    return cfg["J"]


def measure_noise(vtg, meter, cfg, lo, echo=print):
    """-> (readings per grey, working tolerance)."""
    echo("\n  Measuring meter noise (3 readings of the dark grey)...")
    _, _, _, rs, bs = measure_balance(vtg, meter, lo, repeats=3)
    noise = max(max(rs) - min(rs), max(bs) - min(bs)) / 2
    reps = 1 if 2 * noise <= cfg["tolerance"] else 3      # noisy meter/dark grey: average 3 readings
    tol = max(cfg["tolerance"], 2 * noise / math.sqrt(reps))
    echo(f"  Noise +-{noise:.2f}%  ->  working tolerance +-{tol:.1f}%"
         + ("  (averaging 3 readings per grey)" if reps > 1 else ""))
    return reps, tol


def learn_from_change(cfg, keys, J, e, last, vals, echo=print):
    """Feed the measured effect of the last change into the model; returns the updated J."""
    if not last:
        return J
    pe, pvals = last
    du = {k: vals[k] - pvals[k] for k in keys if vals[k] != pvals[k]}
    if not du:
        return J
    de = [e[i] - pe[i] for i in range(4)]
    pred = [sum(J[i][j] * du.get(k, 0) for j, k in enumerate(keys)) for i in range(4)]
    echo("  Predicted change  dark R {:+.1f} B {:+.1f}  bright R {:+.1f} B {:+.1f}".format(*pred))
    echo("  Measured change   dark R {:+.1f} B {:+.1f}  bright R {:+.1f} B {:+.1f}".format(*de))
    cfg["history"].append([du, de])
    J, exact = fit_J(cfg["history"], keys, J)
    cfg["J"], cfg["J_exact"] = J, cfg.get("J_exact") or exact
    save_config(cfg)
    return J


def plan_round(cfg, keys, J, e, vals):
    """Next whole-step changes. -> (steps, predicted errors, parked controls, stop) where stop is
    None, 'limits' (every useful control is at its limit) or 'one_step' (one step would not help)."""
    limits = parse_limits(cfg)
    moved = {k for du, _ in cfg["history"] for k in du}
    damp = 1.0 if cfg.get("J_exact") else 0.7
    scale = {k: damp * (0.5 if k not in moved and k[1] == "c" else 1.0) for k in keys}
    if not cfg["history"] and any(k[1] == "d" for k in keys):
        # nothing known about this set yet: move only the drives, on the bright grey, so they are measured cleanly
        dk = [k for k in keys if k[1] == "d"]
        Jb = [[J[i][keys.index(k)] for k in dk] for i in (2, 3)] + [[0.0] * len(dk)] * 2
        ub, parked = plan_steps(Jb, e[2:] + [0, 0], dk, vals, limits, scale)
        u = [ub[dk.index(k)] if k in dk else 0.0 for k in keys]
    else:
        u, parked = plan_steps(J, e, keys, vals, limits, scale)
    steps = [round(x) for x in u]
    if not cfg.get("J_exact"):
        # still guessing how this set responds: never jump more than 4 steps at once
        steps = [max(-4, min(4, x)) for x in steps]
    if not any(steps):
        for j in sorted(range(len(keys)), key=lambda j: -abs(u[j])):
            s1 = 1 if u[j] > 0 else -1
            lim = limits.get(keys[j])
            if not lim or lim[0] <= vals[keys[j]] + s1 <= lim[1]:
                steps[j] = s1
                break
        if not any(steps):
            return steps, list(e), parked, "limits"
    pred = [e[i] + sum(J[i][j] * steps[j] for j in range(len(keys))) for i in range(4)]
    if cfg.get("J_exact") and max(map(abs, pred)) >= max(map(abs, e)) - 0.2:
        return steps, pred, parked, "one_step"
    return steps, pred, parked, None


def print_round(rnd, lo, hi, yl, yh, e, tol, echo=print):
    rl, bl, rh, bh = e
    echo(f"\n  Round {rnd}")
    echo(f"   {lo}% grey (Y {yl:.2f})              {hi}% grey (Y {yh:.2f})")
    for name, e1, e2 in (("R", rl, rh), ("B", bl, bh)):
        echo(f"   {name} {100 + e1:6.1f}% {'ok' if abs(e1) <= tol else '  '} {bar(100 + e1, 16)}"
             f"   {name} {100 + e2:6.1f}% {'ok' if abs(e2) <= tol else '  '} {bar(100 + e2, 16)}")


def screen_balance(vtg, meter, cfg):
    lo, hi = check_levels(cfg)
    keys = adjust_keys(cfg)
    a = lo / hi
    print("\n== Step 3: White balance (service menu) ==")
    print(f"""  Measures a dark ({lo}%) and a bright ({hi}%) grey, then tells you exactly which
  service values to set. You adjust: {', '.join(nm(cfg, k) for k in keys)}.
  The first suggestions are educated guesses; after each change the tool learns how
  this set responds, and usually lands within tolerance in 3-5 rounds.""")
    if not keys:
        print("  No controls set for this profile (Settings -> adjust).")
        return
    ask_values(cfg, keys)
    vals = cfg["values"]
    J = init_model(cfg, keys, a)
    reps, tol = measure_noise(vtg, meter, cfg, lo)

    last = None
    rnd = 0
    while True:
        rnd += 1
        rl, bl, yl, _, _ = measure_balance(vtg, meter, lo, reps)
        rh, bh, yh, _, _ = measure_balance(vtg, meter, hi, reps)
        e = [rl, bl, rh, bh]
        J = learn_from_change(cfg, keys, J, e, last, vals)
        print_round(rnd, lo, hi, yl, yh, e, tol)

        if all(abs(v) <= tol for v in e):
            print("\n  DONE - both greys are within tolerance. Run the Full report to check all levels.")
            break

        steps, pred, parked, stop = plan_round(cfg, keys, J, e, vals)
        limits = parse_limits(cfg)
        for k in parked:
            print(f"  ({nm(cfg, k)} is at its limit {limits[k]} - the other controls make up for it)")
        if stop == "limits":
            print("\n  All useful controls are at their limits - this is as close as the set can get.")
            break
        if stop == "one_step":
            print("\n  DONE - as close as one step of these controls allows. Run the Full report.")
            break

        conf = "learned from this set" if cfg.get("J_exact") else "first guesses - will sharpen"
        print(f"\n  SET THESE ({conf}):")
        new = dict(vals)
        for k, s in zip(keys, steps):
            if s:
                new[k] = vals[k] + s
                warn = "   <- below 0: if the menu stops at 0, set 0 and type what you set" \
                    if new[k] < 0 <= vals[k] and k not in limits else ""
                print(f"    {nm(cfg, k):18s} {vals[k]:4d} -> {new[k]:4d}  ({s:+d}){warn}")
        print("    expected after:  dark R {:.1f}% B {:.1f}%   bright R {:.1f}% B {:.1f}%".format(*[100 + p for p in pred]))
        codes = " ".join(f"{k}={nm(cfg, k)}" for k in keys)
        aa = ask(f"\n  Enter = I set exactly these | type what you set, e.g. '{keys[0]} 35 {keys[-1]}+1' ({codes})"
                 "\n  | r = re-measure without changes | o = show original values | q = stop: ").strip().lower()
        if aa == "q":
            break
        if aa == "o":
            orig = cfg.get("original_values", {})
            print("  Original values (" + str(orig.get("saved", "?")) + "): "
                  + ", ".join(f"{nm(cfg, k)} {orig[k]}" for k in keys if k in orig))
            aa = ask("  Enter = set the suggestion anyway, r = re-measure: ").strip().lower()
        if aa == "r":
            new = dict(vals)
        elif aa:
            new = parse_changes(aa, vals)
            bad = [k for k in new if k not in keys and new[k] != vals.get(k)]
            if bad:
                print(f"  ({', '.join(bad)} is not one of this profile's controls - ignored. Add it under Settings -> adjust.)")
                for k in bad:
                    if k in vals:
                        new[k] = vals[k]
                    else:
                        del new[k]
            if new == vals:
                print("  (nothing recognised - nothing changed; measuring again)")
        apply_demo(cfg, vals, new)
        last = (e, dict(vals))
        vals.update(new)
        save_config(cfg)
    print("  Current values: " + ", ".join(f"{nm(cfg, k)} {vals[k]}" for k in keys))
    print("  Tip: drive changes alter brightness slightly - re-check Step 1 and Step 2 afterwards.")


# ----------------------------------------------------------------- automatic white balance
# The same measure -> learn -> plan rounds as Step 3, but the changes go straight to the set
# through a servicelink (serial port, or a dry run that only logs). Guard rails for real hardware:
# limits, a maximum distance from the original values, a round cap, and a stop on divergence.

def parse_codes(cfg):
    out = {}
    for key, code in re.findall(r"(rc|gc|bc|rd|gd|bd)\s*[:=]\s*([^,;\s]+)", str(cfg.get("service_codes", ""))):
        out[key] = code
    return out


def auto_balance(vtg, meter, cfg, link, max_rounds=12, echo=print):
    """Measure the dark and bright grey, send gain/bias changes through link, repeat.
    Returns {'status', 'rounds', 'errors', 'values', 'sent'}; status is one of
    ok, one_step, limits, max_change, diverging, stalled, max_rounds, dry_run."""
    lo, hi = check_levels(cfg)
    keys = adjust_keys(cfg)
    if not keys:
        raise RuntimeError("No controls set for this profile (Settings -> adjust).")
    vals = cfg.setdefault("values", {})
    missing = [k for k in keys if vals.get(k) is None]
    if missing:
        raise RuntimeError("Current service values unknown for " + ", ".join(nm(cfg, k) for k in missing)
                           + " - type them in Step 3 first (they are the starting point and the backup).")
    orig = cfg.setdefault("original_values", {})
    for k in keys:
        orig.setdefault(k, vals[k])
    orig.setdefault("saved", datetime.now().strftime("%Y-%m-%d %H:%M"))
    limits = parse_limits(cfg)
    max_change = int(cfg.get("max_change") or 0)
    settle = float(cfg.get("settle") or 0)

    J = init_model(cfg, keys, lo / hi)
    reps, tol = measure_noise(vtg, meter, cfg, lo, echo)
    result = {"status": "max_rounds", "rounds": 0, "errors": [], "values": vals, "sent": [], "tolerance": tol}
    last, worse, best, stale = None, 0, float("inf"), 0
    for rnd in range(1, max_rounds + 1):
        rl, bl, yl, _, _ = measure_balance(vtg, meter, lo, reps)
        rh, bh, yh, _, _ = measure_balance(vtg, meter, hi, reps)
        e = [rl, bl, rh, bh]
        result["rounds"] = rnd
        result["errors"].append(e)
        J = learn_from_change(cfg, keys, J, e, last, vals, echo)
        print_round(rnd, lo, hi, yl, yh, e, tol, echo)
        if all(abs(v) <= tol for v in e):
            result["status"] = "ok"
            break
        err = max(map(abs, e))
        if last and err > max(map(abs, last[0])) + tol:
            worse += 1
            if worse >= 2:
                result["status"] = "diverging"
                break
        else:
            worse = 0
        if err < best - 0.1:
            best, stale = err, 0
        else:
            stale += 1
            if stale >= 3:
                result["status"] = "stalled"
                break

        steps, pred, parked, stop = plan_round(cfg, keys, J, e, vals)
        for k in parked:
            echo(f"  ({nm(cfg, k)} is at its limit {limits[k]} - the other controls make up for it)")
        if stop:
            result["status"] = stop
            break
        new = {k: vals[k] + s for k, s in zip(keys, steps) if s}
        if max_change:
            far = [k for k, v in new.items() if abs(v - orig[k]) > max_change]
            if far:
                echo("  Would move " + ", ".join(f"{nm(cfg, k)} to {new[k]}" for k in far)
                     + f", more than {max_change} from the original - stopping to be safe (Settings -> max_change).")
                result["status"] = "max_change"
                break
        echo("  Sending (" + link.name + "): " + ", ".join(f"{nm(cfg, k)} {vals[k]} -> {v}" for k, v in new.items())
             + "   expected after: dark R {:.1f}% B {:.1f}%  bright R {:.1f}% B {:.1f}%".format(*[100 + p for p in pred]))
        link.send_values({k: (vals[k], v) for k, v in new.items()})
        if not link.moves_display:
            echo("  Dry run on a real set: nothing was sent, so the picture did not change. Stopping after one round.")
            result["status"] = "dry_run"
            break
        last = (e, dict(vals))
        vals.update(new)
        save_config(cfg)
        if settle:
            time.sleep(settle)
    result["sent"] = list(link.sent)
    save_config(cfg)
    return result


def verify_greyscale(vtg, meter, cfg, levels=(0, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100)):
    """Measure a greyscale and compare it with the profile's targets: white point (dE2000 per level),
    gamma, and peak white. Primaries can't be changed by gain/bias, so they are not part of this."""
    data = {}
    for pct in levels:
        vtg.show(pct)
        data[pct] = meter.read()
    Yw, Yb = data[100][1], data[0][1]
    rows = []
    for pct in sorted(data):
        XYZ = data[pct]
        gam = math.log(max(XYZ[1], 1e-6) / Yw) / math.log(pct / 100) if 0 < pct < 100 else None
        rows.append({"level": pct, "Y": XYZ[1], "xy": xyz_to_xy(*XYZ), "gamma": gam,
                     "de": grey_de(XYZ, Yw) if pct >= 10 else None})
    des = [r["de"] for r in rows if r["de"] is not None]
    gams = [r["gamma"] for r in rows if r["gamma"] is not None and r["level"] >= 20]
    return {"rows": rows, "white_Y": Yw, "black_Y": Yb, "white_xy": xyz_to_xy(*data[100]),
            "de_avg": sum(des) / len(des), "de_max": max(des),
            "gamma_avg": sum(gams) / len(gams) if gams else float("nan"),
            "gamma_target": cfg["gamma"], "white_target": cfg["white_target"], "target_xy": WP}


def print_verify(v, echo=print):
    echo("\n  Level   Y cd/m2   gamma   dE2000   x       y")
    for r in v["rows"]:
        g = f"{r['gamma']:5.2f}" if r["gamma"] is not None else "  -  "
        d = f"{r['de']:6.2f}" if r["de"] is not None else "   -  "
        echo(f"  {r['level']:3d}%  {r['Y']:9.3f}   {g}   {d}   {r['xy'][0]:.4f}  {r['xy'][1]:.4f}")
    echo(f"  White {v['white_xy'][0]:.4f},{v['white_xy'][1]:.4f} (target {v['target_xy'][0]:.4f},{v['target_xy'][1]:.4f})"
         f"  {v['white_Y']:.1f} cd/m2 (target {v['white_target']:.0f})")
    echo(f"  Greyscale dE2000 average {v['de_avg']:.2f}, worst {v['de_max']:.2f}   "
         f"gamma {v['gamma_avg']:.2f} (target {v['gamma_target']})")
    if abs(v["gamma_avg"] - v["gamma_target"]) > 0.1:
        echo("  Gamma is off target: that is Brightness/black level (Step 1), not gain/bias.")


AUTO_STATUS = {
    "ok": "DONE - both greys are within tolerance.",
    "one_step": "DONE - as close as one step of these controls allows.",
    "limits": "All useful controls are at their limits - this is as close as the set can get.",
    "max_change": "Stopped: the next change would go too far from the original values.",
    "diverging": "Stopped: the error grew twice in a row. The commands may not do what the template assumes.",
    "stalled": "Stopped: three rounds without getting closer (meter noise, or controls at their limits).",
    "max_rounds": "Stopped after the maximum number of rounds.",
    "dry_run": "Dry run finished: the log above shows what would have been sent.",
}


def make_link(cfg, dry, echo=print, log_path=None):
    import servicelink
    codes = parse_codes(cfg)
    if dry:
        return servicelink.DryRunLink(cfg.get("service_cmd") or "{code}={value}\\r", codes,
                                      sim_tv=cfg.get("_demo_tv"), echo=echo, log_path=log_path)
    g = cfg["_global"]
    if not g.get("service_port"):
        g["service_port"] = ask("  COM port of the adapter on the BVM's service/remote port (e.g. COM5): ").strip()
        save_global(g)
    return servicelink.SerialLink(g["service_port"], cfg.get("service_cmd"), codes,
                                  baud=g.get("service_baud") or 9600, fmt=g.get("service_format") or "8N1",
                                  echo=echo, log_path=log_path)


def screen_auto(vtg, meter, cfg):
    print("\n== Automatic white balance (sends gain/bias to the set) - EXPERIMENTAL ==")
    print("""  Measures the dark and bright grey with the ColorMunki and sends the gain/bias changes
  straight to the set, round after round, until it is within tolerance.
  DRY RUN only logs the commands it would send (safe; in demo mode the simulated set follows them).
  SERIAL sends them with the profile's service_cmd template - only once the BVM's command
  format is known. Every byte is logged to service-log-*.txt.""")
    demo = bool(cfg.get("_demo_tv"))
    keys = adjust_keys(cfg)
    if demo:
        for k in keys:
            cfg.setdefault("values", {}).setdefault(k, 0)
    else:
        ask_values(cfg, keys)
    choice = "d" if demo else ask("  d = dry run (default), s = send over serial: ").strip().lower() or "d"
    if choice == "s" and not cfg.get("service_cmd"):
        print("  No service_cmd template in this profile yet (Settings) - running as a dry run.")
        choice = "d"
    log_path = os.path.join(HERE, f"service-log-{datetime.now():%Y%m%d-%H%M%S}.txt")
    link = make_link(cfg, choice != "s", log_path=log_path)
    try:
        res = auto_balance(vtg, meter, cfg, link, max_rounds=int(cfg.get("max_rounds") or 12))
    finally:
        link.close()
    print("\n  " + AUTO_STATUS.get(res["status"], res["status"]))
    print("  Current values: " + ", ".join(f"{nm(cfg, k)} {cfg['values'][k]}" for k in keys))
    print(f"  Log: {log_path}")
    if res["status"] in ("ok", "one_step", "limits", "stalled"):
        print("\n  Checking the whole greyscale against the targets...")
        print_verify(verify_greyscale(vtg, meter, cfg))


class _FastFakeMeter(FakeMeter):
    def read(self):
        return apply_matrix(self.tv.light(), self.matrix)


def simulate(rounds=12, seed=None, echo=print):
    """Run the automatic loop end to end with no hardware: simulated BVM, VTG and meter, dry-run link."""
    import random
    import servicelink
    if seed is not None:
        random.seed(seed)
    tv = FakeTV()
    vtg, meter = FakeVTG(tv), _FastFakeMeter(tv)
    cfg = dict(PROFILE_DEFAULTS, **TEMPLATES[2][1])
    cfg.update(name="BVM-D14H5 (simulated)", _slug="_simulated", values={k: 0 for k in ALL_KEYS},
               limits="rc:-30-30,bc:-30-30,rd:-30-30,bd:-30-30", settle=0, max_change=25, _demo_tv=tv)
    global save_config
    real_save = save_config
    save_config = lambda prof: None           # never write a profile from the simulator
    try:
        set_white_point(cfg)
        link = servicelink.DryRunLink(cfg.get("service_cmd") or "{code}={value}\\r", sim_tv=tv, echo=echo)
        res = auto_balance(vtg, meter, cfg, link, max_rounds=rounds, echo=echo)
        echo("\n  " + AUTO_STATUS.get(res["status"], res["status"]))
        ver = verify_greyscale(vtg, meter, cfg)
        print_verify(ver, echo)
    finally:
        save_config = real_save
    res["verify"] = ver
    return res


def screen_report(vtg, meter, cfg):
    gamma = cfg["gamma"]
    print("\n== Full measurement and report ==")
    rows = []
    steps = [100, 0, 10, 20, 30, 40, 50, 60, 70, 80, 90]
    data = {}
    for pct in steps:
        print(f"  measuring {pct:3d}% grey...", end="", flush=True)
        vtg.show(pct)
        data[pct] = meter.read()
        print(f" Y {data[pct][1]:.2f}")
    Yw, Yb = data[100][1], data[0][1]
    if Yw <= 0.1:
        raise RuntimeError(f"White reads {Yw:.2f} cd/m2 - is the meter on the screen and the TV showing the white box?")
    lines = [f"VTG Calibrator report  {datetime.now():%Y-%m-%d %H:%M}",
             f"White {Yw:.1f} cd/m2   Black {Yb:.3f} cd/m2   Contrast {Yw / max(Yb, 1e-3):.0f}:1   Target gamma {gamma}",
             "", " Level     Y cd/m2   gamma   R%     G%     B%     dE2000   x       y"]
    errors = []
    for pct in sorted(data):
        XYZ = data[pct]
        x, y = xyz_to_xy(*XYZ)
        r, g, b = xyz_to_rgb_balance(*XYZ)
        de = grey_de(XYZ, Yw)
        gam = math.log(max(XYZ[1], 1e-6) / Yw) / math.log(pct / 100) if 0 < pct < 100 else float("nan")
        if pct >= 10:
            errors.append(de)
        rows.append((pct, XYZ[1], gam, r, g, b, de, x, y))
        gs = f"{gam:5.2f}" if not math.isnan(gam) else "  -  "
        lines.append(f" {pct:3d}%  {XYZ[1]:10.3f}   {gs}   {r:5.1f}  {g:5.1f}  {b:5.1f}   {de:6.2f}   {x:.4f}  {y:.4f}")
    lines.append(f"\nGreyscale dE2000 (10-100%): average {sum(errors) / len(errors):.2f}, worst {max(errors):.2f}"
                 "   (under 3 is invisible, under 1 is excellent)")

    # ---- what to do next
    tips = []
    worst = max((r for r in rows if isinstance(r[0], int) and r[0] >= 10), key=lambda r: r[6])
    if worst[6] > 3:
        part = "dark greys -> cutoff" if worst[0] <= 30 else "bright greys -> drive" if worst[0] >= 70 else "mid greys"
        tips.append(f"Grey tint is visible (worst dE {worst[6]:.1f} at {worst[0]}%, {part}). Run Step 3 (White balance).")
        if 40 <= worst[0] <= 60:
            lo_ok = all(r[6] < 2 for r in rows if isinstance(r[0], int) and r[0] in (20, 30, 80, 90))
            if lo_ok:
                tips.append("Ends are fine but the middle is off: that is the tube's own tracking. Try Settings "
                            "low_level 40 / high_level 70 and run Step 3 again for a better compromise.")
    shadow = [r[2] for r in rows if isinstance(r[0], int) and 10 <= r[0] <= 30]
    if shadow:
        sg = sum(shadow) / len(shadow)
        if sg > gamma + 0.15:
            tips.append(f"Shadows are darker than target (gamma {sg:.2f} at 10-30%). Brightness +1, then check PLUGE "
                        "(Step 1) - if the -2% bar becomes visible, go back: correct black matters more.")
        elif sg < gamma - 0.15:
            tips.append(f"Shadows are lighter than target (gamma {sg:.2f} at 10-30%). Brightness -1, then check that "
                        "the +2% PLUGE bar is still visible.")
    if abs(Yw - cfg["white_target"]) > 0.05 * cfg["white_target"]:
        tips.append(f"White is {Yw:.0f} cd/m2, target {cfg['white_target']:.0f}. Run Step 2 (Contrast).")
    lines += ["", "WHAT TO DO NEXT:"] + ["  - " + t for t in tips] if tips else ["", "WHAT TO DO NEXT: nothing - this is well calibrated."]

    lines += ["", " Colour     Y cd/m2   x       y       Rec.709 x/y      distance"]
    prim = {}
    for colour in ("red", "green", "blue", "cyan", "magenta", "yellow"):
        vtg.show(100, colour)
        XYZ = meter.read()
        x, y = xyz_to_xy(*XYZ)
        tx, ty = REC709[colour]
        lines.append(f" {colour:8s} {XYZ[1]:9.2f}   {x:.4f}  {y:.4f}  {tx:.3f}/{ty:.3f}     {math.hypot(x - tx, y - ty):.4f}")
        prim[colour] = [round(v, 5) for v in XYZ]
        rows.append((colour, XYZ[1], "", "", "", "", "", x, y))
    lines.append("\n(Primary colours depend on the CRT phosphors and can't be adjusted - they are for information.)")
    vtg.show(100)

    shadow_all = [r[2] for r in rows if isinstance(r[0], int) and 10 <= r[0] <= 90]
    summary = {"date": datetime.now().strftime("%Y-%m-%d %H:%M"), "white": round(Yw, 2), "black": round(Yb, 4),
               "avg_de": round(sum(errors) / len(errors), 2), "worst_de": round(max(errors), 2),
               "gamma": round(sum(shadow_all) / len(shadow_all), 3), "primaries": prim,
               "greys": {str(p): [round(v, 5) for v in data[p]] for p in sorted(data)}}
    history = cfg.setdefault("reports", [])
    if history and history[-1].get("white"):
        prev = history[-1]
        lines += ["", f"SINCE LAST REPORT ({prev['date']}):",
                  f"  white {prev['white']:.1f} -> {Yw:.1f} cd/m2 ({100 * (Yw / prev['white'] - 1):+.0f}%)",
                  f"  black {prev['black']:.3f} -> {Yb:.3f} cd/m2",
                  f"  greyscale dE avg {prev['avg_de']:.2f} -> {summary['avg_de']:.2f}, worst {prev['worst_de']:.2f} -> {summary['worst_de']:.2f}",
                  f"  gamma {prev['gamma']:.2f} -> {summary['gamma']:.2f}"]
        if len(history) >= 2 and Yw < 0.85 * history[0]["white"]:
            lines.append(f"  Peak white is {100 * (1 - Yw / history[0]['white']):.0f}% below the first report "
                         f"({history[0]['date']}) - normal tube ageing if contrast is unchanged.")
    history.append(summary)
    save_config(cfg)

    lines.insert(0, f"TV: {cfg['name']}   target white {cfg['white_point']}")
    text = "\n".join(lines)
    print("\n" + text)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    rdir = os.path.join(PROFILES_DIR, cfg["_slug"], "reports")
    os.makedirs(rdir, exist_ok=True)
    path = os.path.join(rdir, f"report-{stamp}")
    with open(path + ".txt", "w", encoding="utf-8") as f:
        f.write(text + "\n")
    with open(path + ".csv", "w", encoding="utf-8") as f:
        f.write("level,Y,gamma,R%,G%,B%,dE2000,x,y\n")
        for row in rows:
            f.write(",".join(f"{v:.4f}" if isinstance(v, float) else str(v) for v in row) + "\n")
    try:
        import report_html
        with open(path + ".html", "w", encoding="utf-8") as f:
            f.write(report_html.build(cfg, rows, summary, tips, cfg.get("reports", []), WP, REC709))
        print(f"\n  Saved {path}.txt, .csv and .html")
        if not cfg.get("_demo_tv"):
            import webbrowser
            webbrowser.open("file:///" + os.path.abspath(path + ".html").replace("\\", "/"))
    except Exception as e:  # the text report is already saved; never lose it over a chart problem
        print(f"\n  Saved {path}.txt and .csv (HTML report failed: {e})")


# ----------------------------------------------------------------- knob mode (pots without numbers)
#
# For sets adjusted with screwdriver pots (older Sony PVM/BVM BKG and GAIN pots), the
# tool can't count steps, so it gives live bars instead. It still avoids see-sawing:
# while you set BKG on the dark grey it aims slightly off-centre, at exactly the point
# where the following GAIN adjustment pulls both greys to 100% together.

def key_pressed():
    if DEMO:            # the simulated hand finishes by itself; piped demo input must not be eaten
        return False
    if os.name == "nt":
        import msvcrt
        hit = False
        while msvcrt.kbhit():
            msvcrt.getwch()
            hit = True
        return hit
    import select
    if select.select([sys.stdin], [], [], 0)[0]:
        sys.stdin.readline()
        return True
    return False


def demo_hand(cfg, ch, kind, dev):
    """Demo only: a simulated person turning the pot part of the way."""
    tv = cfg.get("_demo_tv")
    if tv:
        tv.knobs[ch + kind] += -dev / (2.5 if kind == "c" else 1.2) * 0.6


def live_phase(vtg, meter, cfg, pct, kind, aims, tol):
    """Live R/B bars at one grey level until both are on their aim twice in a row, or a key is pressed."""
    vtg.show(pct)
    print(f"  Press Enter when done (it also stops by itself when both are on target).")
    good = 0
    while True:
        XYZ = meter.read()
        r, g, b = xyz_to_rgb_balance(*XYZ)
        if XYZ[1] <= 0.01 or g <= 0:
            raise RuntimeError("The grey reads as black. Is the meter on the white box?")
        err = {"r": 100 * r / g - 100, "b": 100 * b / g - 100}
        parts = []
        for ch in "rb":
            dev = err[ch] - aims[ch]
            name = nm(cfg, ch + kind)
            if abs(dev) <= tol:
                parts.append(f"{name}: OK      ")
            else:
                parts.append(f"{name}: {'less' if dev > 0 else 'more'} {abs(dev):4.1f}%")
            demo_hand(cfg, ch, kind, dev if abs(dev) > tol else 0)
        bars = "  ".join(f"{c.upper()} {bar(100 + err[c] - aims[c], 16)}" for c in "rb")
        print(f"  {pct}%  {bars}   " + " | ".join(parts))
        good = good + 1 if all(abs(err[c] - aims[c]) <= tol for c in "rb") else 0
        if good >= 2 or key_pressed():
            return


def screen_balance_knobs(vtg, meter, cfg):
    (lo, hi), tol = check_levels(cfg), cfg["tolerance"]
    has_cut = any(k in adjust_keys(cfg) for k in ("rc", "bc"))
    a = lo / hi
    print("\n== Step 3: White balance (pots) ==")
    print(f"""  'more/less' means more or less of that colour. The first turn tells you which
  way the pot goes. Turn slowly - each reading takes a few seconds.
  Green is the reference; you only touch Red and Blue.""")
    for cycle in range(1, 6):
        rl, bl, _, _, _ = measure_balance(vtg, meter, lo)
        rh, bh, _, _, _ = measure_balance(vtg, meter, hi)
        print(f"\n  Check {cycle}:  dark {lo}%  R {100 + rl:.1f}%  B {100 + bl:.1f}%    "
              f"bright {hi}%  R {100 + rh:.1f}%  B {100 + bh:.1f}%")
        if all(abs(v) <= tol for v in (rl, bl, rh, bh)):
            print("  DONE - both greys are within tolerance. Run the Full report to check all levels.")
            return
        if has_cut:
            aims = {"r": (rh - a * rl) / (1 - a), "b": (bh - a * bl) / (1 - a)}
            print(f"\n  1) {nm(cfg, 'rc')} / {nm(cfg, 'bc')} on the DARK grey. Centre the bars "
                  f"(they already include the offset that the {nm(cfg, 'rd')} / {nm(cfg, 'bd')} step will remove).")
            live_phase(vtg, meter, cfg, lo, "c", aims, tol / 2)
        print(f"\n  2) {nm(cfg, 'rd')} / {nm(cfg, 'bd')} on the BRIGHT grey. Centre the bars.")
        live_phase(vtg, meter, cfg, hi, "d", {"r": 0.0, "b": 0.0}, tol / 2)
    print("  Stopped after 5 checks. Run the Full report and send it to Claude if it still won't settle.")


def screen_white_knob(vtg, meter, cfg):
    target = cfg["white_target"]
    print(f"\n== Step 2: Peak white (Contrast knob) ==\n  Target {target} cd/m2. Turn Contrast slowly; "
          "stop earlier if the white box blooms or the picture size breathes.")
    vtg.show(100)
    print("  Press Enter when done.")
    while True:
        Y = meter.read()[1]
        err = Y - target
        tip = "on target" if abs(err) <= max(2.0, 0.02 * target) else ("lower" if err > 0 else "raise") + f" contrast ({abs(err):.0f} cd/m2 {'over' if err > 0 else 'under'})"
        print(f"  White {Y:6.1f} cd/m2   {tip}")
        tv = cfg.get("_demo_tv")
        if tv:
            tv.knobs["c"] -= err / 3 * 0.6
        if key_pressed() or (tv and abs(err) <= 2):
            return


def screen_white_any(vtg, meter, cfg):
    (screen_white_knob if str(cfg["contrast"]).lower().startswith("knob") else screen_white)(vtg, meter, cfg)


def screen_balance_any(vtg, meter, cfg):
    (screen_balance_knobs if str(cfg["controls"]).lower().startswith("knob") else screen_balance)(vtg, meter, cfg)


# ----------------------------------------------------------------- profiles

PROFILES_DIR = os.path.join(HERE, "profiles")
GLOBAL_FILE = os.path.join(HERE, "vtgcal.json")
GLOBAL_DEFAULTS = {"port": "", "spotread": "", "display_type": "r", "last_profile": "",
                   "probe_port": "", "probe_baud": "9600", "probe_prefix": "yes",
                   "service_port": "", "service_baud": "9600", "service_format": "8N1"}

PROFILE_DEFAULTS = {
    "name": "", "white_point": "D65", "gamma": 2.4, "white_target": 100.0,
    "low_level": 30, "high_level": 80, "tolerance": 1.0,
    "controls": "numbers", "adjust": "rc,bc,rd,bd", "names": {}, "limits": "",
    "contrast": "numbers", "sync": "RGBS", "vtg_rate": "480i 60 Hz", "notes": "",
    "ccss": "", "chroma": "numbers",
    "service_cmd": "", "service_codes": "", "max_change": 12, "max_rounds": 12, "settle": 1.5,
}
PROFILE_HELP = {
    "name": "name shown in the list",
    "white_point": "D65 (video standard) or D93 (bluer, Japanese/broadcast) or x,y e.g. 0.300,0.315",
    "gamma": "target gamma; 2.4 for a dark room, 2.2 for a lit room",
    "white_target": "peak white in cd/m2 (80-120 typical; PVM/BVMs often 100)",
    "low_level": "dark grey % used for cutoff/bias/BKG",
    "high_level": "bright grey % used for drive/gain",
    "tolerance": "+-% the R and B balance must reach",
    "controls": "numbers (menu values) or knobs (pots without numbers)",
    "adjust": "controls you will turn: rc gc bc = R/G/B cutoff (bias, BKG, black offset), "
              "rd gd bd = R/G/B drive (gain), comma separated",
    "names": "what the set calls each control",
    "limits": "lowest-highest value each control accepts, e.g. rc:0-15,gc:0-15,rd:0-63,bd:0-63 (empty = unknown)",
    "contrast": "numbers or knob",
    "sync": "VTG sync type: RGBS, RGBHV, RGsB",
    "vtg_rate": "reminder of which VTG rate to pick on its front panel",
    "notes": "anything: input used, service menu code, cable...",
    "ccss": "path to a CRT spectral correction file (.ccss) for the ColorMunki, empty = none",
    "chroma": "Chroma/Phase controls: numbers or knob",
    "service_cmd": "automatic white balance: command template for the set's service port, e.g. {code}={value}\\r "
                   "(fields {code} {key} {value} {delta} {old} {hex2}); empty = unknown, dry run only",
    "service_codes": "what the set calls each control in that command, e.g. rd:RGAIN,bd:BGAIN,rc:RBIAS,bc:BBIAS",
    "max_change": "automatic mode never moves a control further than this from its original value (0 = no limit)",
    "max_rounds": "automatic mode gives up after this many rounds",
    "settle": "seconds to wait after sending before measuring again",
}
TEMPLATES = [
    ("Bang & Olufsen BeoVision 3-28 (from its service manual)",
     {"adjust": "rc,gc,rd,bd", "contrast": "numbers",
      "names": {"rc": "BLACK OFFSET R", "gc": "BLACK OFFSET G", "rd": "R-DR", "gd": "G-DR", "bd": "B-DR"},
      "notes": "Service mode: open a SETUP menu, Beo4 0 0 GO within 3 s -> MONITOR -> PICTURE ADJUSTMENTS. "
               "Do not change OFFSET REGULATION. Manual adjusts with TV MENU-OPTIONS-PICTURE "
               "Brightness/Contrast/Colour at 32. No blue black offset: blue is the black reference."}),
    ("Generic service menu with numbers (R/B cutoff + R/B drive)",
     {"adjust": "rc,bc,rd,bd", "contrast": "numbers"}),
    ("Sony BVM-D / PVM with menu white balance (BIAS / GAIN)",
     {"adjust": "rc,bc,rd,bd", "contrast": "knob", "low_level": 20, "high_level": 100,
      "names": {"rc": "R BIAS", "gc": "G BIAS", "bc": "B BIAS", "rd": "R GAIN", "gd": "G GAIN", "bd": "B GAIN"},
      "notes": "COLOR TEMP ADJ -> MANUAL -> ADJUST: CONTRAST knob = R, BRIGHT = G, CHROMA = B, UP/DOWN toggles "
               "gain/bias, ENTER stores. Sony factory: 20 IRE window 2.7 cd/m2, 100 IRE 120 cd/m2, "
               "D65 0.313/0.329, D93 0.283/0.297. Green is left as the reference."}),
    ("Sony PVM/BVM with screwdriver pots (BKG / GAIN, no numbers)",
     {"controls": "knobs", "adjust": "rc,bc,rd,bd", "contrast": "knob",
      "names": {"rc": "R BKG", "gc": "G BKG", "bc": "B BKG", "rd": "R GAIN", "gd": "G GAIN", "bd": "B GAIN"}}),
]


def slugify(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "tv"


def list_profiles():
    out = []
    if os.path.isdir(PROFILES_DIR):
        for d in sorted(os.listdir(PROFILES_DIR)):
            if os.path.exists(os.path.join(PROFILES_DIR, d, "profile.json")):
                out.append(load_profile(d))
    return out


def load_profile(slug):
    prof = dict(PROFILE_DEFAULTS)
    with open(os.path.join(PROFILES_DIR, slug, "profile.json"), encoding="utf-8") as f:
        prof.update(json.load(f))
    prof["_slug"] = slug
    return prof


def save_config(prof):
    """Save the active profile (name kept for the calls in the screens above)."""
    d = os.path.join(PROFILES_DIR, prof["_slug"])
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, "profile.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({k: v for k, v in prof.items() if not k.startswith("_")}, f, indent=2)
    os.replace(tmp, os.path.join(d, "profile.json"))


def load_global():
    g = dict(GLOBAL_DEFAULTS)
    if os.path.exists(GLOBAL_FILE):
        with open(GLOBAL_FILE, encoding="utf-8") as f:
            g.update(json.load(f))
    return g


def save_global(g):
    with open(GLOBAL_FILE, "w", encoding="utf-8") as f:
        json.dump(g, f, indent=2)


def set_white_point(prof):
    global WP
    v = str(prof["white_point"]).upper().replace(" ", "")
    if v in WHITE_POINTS:
        WP = WHITE_POINTS[v]
    else:
        try:
            x, y = (float(t) for t in v.split(","))
            WP = (x, y)
        except ValueError:
            print(f"  (white point {prof['white_point']!r} not understood - using D65)")
            WP = D65


def activate(prof, vtg, g):
    set_white_point(prof)
    g["last_profile"] = prof["_slug"]
    save_global(g)
    try:
        vtg.setup(prof["sync"])
    except VTGError as e:
        print("  (warning)", e)
    print(f"\n  Active TV: {prof['name']}   white {prof['white_point']}, gamma {prof['gamma']}, "
          f"{prof['white_target']:.0f} cd/m2, sync {prof['sync']}")
    print(f"  Set the VTG front panel to: {prof['vtg_rate']}")
    if prof["notes"]:
        print(f"  Notes: {prof['notes']}")
    print("  Let this set warm up 30 minutes and degauss it before measuring.")


def new_profile():
    print("\n== New TV profile ==")
    name = ask("  Name (e.g. 'PVM-20M4 bedroom'): ").strip()
    if not name:
        return None
    slug = base = slugify(name)
    i = 2
    while os.path.exists(os.path.join(PROFILES_DIR, slug)):
        slug, i = f"{base}-{i}", i + 1
    for i, (label, _) in enumerate(TEMPLATES, 1):
        print(f"  {i}. {label}")
    t = ask("  Which kind of set? [1]: ").strip() or "1"
    prof = dict(PROFILE_DEFAULTS)
    prof.update(TEMPLATES[int(t) - 1][1] if t.isdigit() and 1 <= int(t) <= len(TEMPLATES) else {})
    prof["name"], prof["_slug"] = name, slug
    print("  Press Enter to keep a value in [brackets].")
    print(f"  Controls: " + ", ".join(f"{k}={nm(prof, k)}" for k in adjust_keys(prof)))
    for k in ("white_point", "white_target", "gamma", "sync", "vtg_rate", "adjust", "names", "notes"):
        edit_field(prof, k)
    save_config(prof)
    print(f"  Saved. The first white balance on this set takes a few more rounds while it learns.")
    return prof


def adjust_keys(cfg):
    a = cfg["adjust"]
    parts = re.split(r"[\s,;]+", a.lower()) if isinstance(a, str) else a
    out = []
    for k in parts:
        if k in ALL_KEYS and k not in out:
            out.append(k)
    return out


def edit_field(prof, k):
    if k == "names":
        if ask("  Rename controls? (y/N): ").strip().lower() == "y":
            names = dict(prof.get("names") or {})
            for key in adjust_keys(prof):
                v = ask(f"    {key} [{nm(prof, key)}]: ").strip()
                if v:
                    names[key] = v
            prof["names"] = names
        return
    v = ask(f"  {k} - {PROFILE_HELP[k]}\n    [{prof[k]}]: ").strip()
    if v:
        d = PROFILE_DEFAULTS[k]
        try:
            prof[k] = float(v) if isinstance(d, float) else int(v) if isinstance(d, int) else v
        except ValueError:
            print("    (not a number - unchanged)")


def screen_profiles(current, vtg, g):
    while True:
        profs = list_profiles()
        print("\n== TV profiles ==")
        for i, p in enumerate(profs, 1):
            last = p.get("reports", [])[-1:] or [None]
            info = (f"last report {last[0]['date']}, dE avg {last[0]['avg_de']:.1f}" if last[0] else "no report yet")
            mark = "*" if current and p["_slug"] == current["_slug"] else " "
            print(f"  {mark}{i}. {p['name']:28s} {p['white_point']:4s} {p['controls']:7s} {info}")
        print("  n. New profile   d. Delete a profile   b. Back")
        c = ask("> ").strip().lower()
        if c == "n":
            p = new_profile()
            if p:
                activate(p, vtg, g)
                return p
        elif c == "d" and profs:
            n = ask("  Number to delete: ").strip()
            if n.isdigit() and 1 <= int(n) <= len(profs):
                p = profs[int(n) - 1]
                if ask(f"  Type the name '{p['name']}' to delete it and its reports: ").strip() == p["name"]:
                    shutil.rmtree(os.path.join(PROFILES_DIR, p["_slug"]))
                    print("  Deleted.")
                    if current and current["_slug"] == p["_slug"]:
                        current = None
        elif c.isdigit() and 1 <= int(c) <= len(profs):
            p = profs[int(c) - 1]
            activate(p, vtg, g)
            return p
        elif c in ("b", ""):
            if current or INPUT_CLOSED:
                return current
            print("  Create or pick a profile first.")


def screen_settings(prof, g):
    print(f"\n== Settings for {prof['name']} ==  (Enter keeps the value)")
    for k in PROFILE_DEFAULTS:
        edit_field(prof, k)
    if prof.get("J") and ask("  Forget what was learned about this set's controls? (y/N): ").strip().lower() == "y":
        for k in ("J", "J_keys", "J_exact", "history", "contrast_k"):
            prof.pop(k, None)
    if ask("  Re-enter the current service values? (y/N): ").strip().lower() == "y":
        prof["values"] = {}
    save_config(prof)
    set_white_point(prof)
    print("\n  Laptop settings:")
    for k, help_ in (("port", "COM port of the USB-serial adapter"), ("spotread", "path to spotread.exe"),
                     ("display_type", "spotread -y letter for the ColorMunki (r = CRT/refresh)"),
                     ("probe_port", "COM port of the adapter wired to the BVM's OPTION connector (BVM probe mode)"),
                     ("probe_baud", "baud rate set for the CA-100 in the BVM (9600 per Sony's manual)"),
                     ("probe_prefix", "start each reading with 'P1 ' like a CA-100Plus (yes/no)"),
                     ("service_port", "COM port of the adapter on the set's service/remote port (automatic mode)"),
                     ("service_baud", "baud rate of that port"),
                     ("service_format", "data bits, parity, stop bits of that port, e.g. 8N1 or 7E2")):
        v = ask(f"  {k} - {help_}\n    [{g[k]}]: ").strip()
        if v:
            g[k] = v
    save_global(g)


# ----------------------------------------------------------------- setup

def find_port(g):
    if g["port"]:
        return g["port"]
    from serial.tools import list_ports
    ports = list(list_ports.comports())
    for i, p in enumerate(ports, 1):
        print(f"  {i}. {p.device}  {p.description}")
    if len(ports) == 1:
        g["port"] = ports[0].device
    elif ports:
        while True:
            n = ask("  Which one is the USB-serial adapter? (number) ").strip()
            if n.isdigit() and 1 <= int(n) <= len(ports):
                g["port"] = ports[int(n) - 1].device
                break
    else:
        g["port"] = ask("  No COM ports found. Type the port (e.g. COM3): ").strip()
    save_global(g)
    return g["port"]


def find_spotread(g):
    if g["spotread"] and os.path.exists(g["spotread"]):
        return g["spotread"]
    found = shutil.which("spotread")
    if not found:
        import glob
        for pattern in (r"C:\Argyll*\bin\spotread.exe", r"C:\Program Files\Argyll*\bin\spotread.exe",
                        os.path.expanduser(r"~\Argyll*\bin\spotread.exe"), os.path.join(HERE, "Argyll*", "bin", "spotread.exe")):
            hits = glob.glob(pattern)
            if hits:
                found = hits[0]
                break
    if not found:
        found = ask("  Where is spotread.exe? (e.g. C:\\Argyll_V3.3.0\\bin\\spotread.exe): ").strip().strip('"')
    g["spotread"] = found
    save_global(g)
    return found


def demo_setup():
    """Separate demo folder with two example sets, so the real profiles are never touched."""
    global PROFILES_DIR, GLOBAL_FILE
    PROFILES_DIR = os.path.join(HERE, "demo-profiles")
    GLOBAL_FILE = os.path.join(HERE, "vtgcal-demo.json")
    if not list_profiles():
        demos = (("BeoVision 3-28 (demo)", TEMPLATES[0][1], {"rc": 5, "gc": 9, "rd": 39, "bd": 34, "c": 32}),
                 ("BVM-D14 (demo, menu)", TEMPLATES[2][1], {"rc": 0, "bc": 0, "rd": 0, "bd": 0}),
                 ("PVM-2130 (demo, pots)", TEMPLATES[3][1], {}))
        for name, tpl, values in demos:
            p = dict(PROFILE_DEFAULTS, **tpl)
            p.update(name=name, _slug=slugify(name), values=dict(values))
            save_config(p)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--demo", action="store_true", help="simulate the VTG, meter and TV")
    ap.add_argument("--auto-sim", action="store_true",
                    help="run the automatic white balance once on a simulated BVM (dry run, no hardware, no menu)")
    args = ap.parse_args()
    if args.auto_sim:
        res = simulate()
        sys.exit(0 if res["status"] in ("ok", "one_step") else 1)

    if args.demo:
        global DEMO
        DEMO = True
        demo_setup()
        g = load_global()
        tv = FakeTV()
        vtg, meter = FakeVTG(tv), FakeMeter(tv)
        print("DEMO MODE - simulated hardware (each profile drives the same simulated set)")
    else:
        g = load_global()
        print("Before you start: TV on for 30 minutes, room dark, HCFR closed, meter on the screen centre.")
        try:
            import serial  # noqa: F401
        except ImportError:
            print("pyserial is missing. Run:  pip install pyserial")
            return
        while True:
            try:
                vtg = VTG(find_port(g))
                break
            except Exception as e:  # serial.SerialException and friends
                print(f"  Could not open {g['port']}: {e}")
                g["port"] = ""
                a = ask("  Pick the port again (Enter), continue WITHOUT the VTG (w, e.g. for BVM probe mode), or quit (q)? ")
                if a.strip().lower() == "q":
                    return
                if a.strip().lower() == "w":
                    vtg = NoVTG()
                    break
        meter = Meter(find_spotread(g), g["display_type"])
        tv = None

    prof = None
    if g["last_profile"] and os.path.exists(os.path.join(PROFILES_DIR, g["last_profile"], "profile.json")):
        prof = load_profile(g["last_profile"])
        activate(prof, vtg, g)
    else:
        prof = screen_profiles(None, vtg, g)
    if not prof:
        return

    menu = [("Test connection", screen_test), ("Warm-up monitor (wait until the tube is stable)", screen_warmup),
            ("Step 1: Black level (Brightness)", screen_black),
            ("Step 2: Peak white (Contrast)", screen_white_any), ("Step 3: White balance", screen_balance_any),
            ("Full measurement + report", screen_report),
            ("Chroma / Phase for component and composite inputs", screen_chroma),
            ("BVM probe mode: let a Sony BVM calibrate itself (experimental)", screen_probe),
            ("Automatic white balance over the service port (experimental, dry run by default)", screen_auto),
            ("Meter correction from phosphors (make on the BVM, copy to similar sets)", screen_meter_correction)]
    while True:
        print(f"\n==== VTG Calibrator ====   TV: {prof['name']}")
        for i, (name, _) in enumerate(menu, 1):
            print(f"  {i}. {name}")
        print("  p. Switch TV / profiles   s. Settings   q. Quit")
        try:
            choice = input("> ").strip().lower()
        except EOFError:
            break
        if choice == "q":
            break
        if choice == "p":
            prof = screen_profiles(prof, vtg, g)
            continue
        if choice == "s":
            screen_settings(prof, g)
            continue
        if choice.isdigit() and 1 <= int(choice) <= len(menu):
            prof["_demo_tv"] = tv
            prof["_global"] = g
            meter.ccss = prof.get("ccss", "")
            meter.matrix = prof.get("meter_matrix")
            try:
                menu[int(choice) - 1][1](vtg, meter, prof)
            except (VTGError, RuntimeError) as e:
                print("\n  PROBLEM:", e)
            except KeyboardInterrupt:
                print("\n  stopped.")


if __name__ == "__main__":
    main()
