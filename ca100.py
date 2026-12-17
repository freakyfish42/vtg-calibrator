"""Pretend to be a Minolta CA-100 colour analyzer, so a Sony BVM can run its own automatic
white balance (COLOR TEMP ADJ -> PROBE -> CA-100) using the ColorMunki's readings.

Protocol (from the Konica Minolta CA-100Plus manual, "CA-100 compatible" mode):
  * RS-232C, 7 data bits, EVEN parity, 2 stop bits, 9600 baud (factory setting)
  * host commands end with CR, LF or CR+LF; several may be joined with '&'
  * F1 / F0 remote on/off, I zero-cal, M0 xyLv / M1 TduvLv, S0-S3 sync, H1/H0 hold,
    Z status, K memory recall, U/A/C/N/O/P/L/J/E/R/G/B/W settings
  * in remote mode the instrument sends a line after EVERY measurement, ending in CR:
      xyLv:    "P1 313;329; 150"      (x, y = 3 decimals without "0.", Lv 4 chars)
      TduvLv:  "P1  6500; 005; 150"
    Confirmed on a real BVM-D14H5J: it needs exactly this (prefix=True, digits=3) and a synced input
    signal. Without the "P1 " it misreads the numbers and drives red (3 digits) or blue (4 digits)
    to REGISTER LIMIT.
"""
import math
import queue
import threading
import time
from datetime import datetime


def cct_duv(x, y):
    """Correlated colour temperature (McCamy) and Duv (distance to the Planckian locus in CIE 1960 uv)."""
    n = (x - 0.3320) / (0.1858 - y)
    T = 449 * n ** 3 + 3525 * n ** 2 + 6823.3 * n + 5520.33
    d = -2 * x + 12 * y + 3
    u, v = 4 * x / d, 6 * y / d
    up = (0.860117757 + 1.54118254e-4 * T + 1.28641212e-7 * T * T) / (1 + 8.42420235e-4 * T + 7.08145163e-7 * T * T)
    vp = (0.317398726 + 4.22806245e-5 * T + 4.20481691e-8 * T * T) / (1 - 2.89741816e-5 * T + 1.61456053e-7 * T * T)
    duv = math.hypot(u - up, v - vp) * (1 if v > vp else -1)
    return T, duv


def fmt_lv(lv):
    """Luminance in at most 4 characters, right-aligned like the CA-100 (e.g. ' 120', '15.0', '2.70')."""
    lv = max(0.0, lv)
    if lv >= 999.5:
        return " 999"
    if lv >= 99.95:
        return f"{lv:4.0f}"
    if lv >= 9.995:
        return f"{lv:4.1f}"
    return f"{lv:4.2f}"


def fmt_measurement(XYZ, mode, prefix=True, digits=3):
    X, Y, Z = XYZ
    s = X + Y + Z
    x, y = (X / s, Y / s) if s > 0 else (0.0, 0.0)
    head = "P1 " if prefix else ""
    if mode == 1:
        T, duv = cct_duv(x, y)
        d = round(abs(duv) * 1000)
        return f"{head}{min(99999, max(0, round(T))):5d};{'-' if duv < 0 else ' '}{d:03d};{fmt_lv(Y)}"
    k = 10 ** digits
    return f"{head}{min(k - 1, round(x * k)):0{digits}d};{min(k - 1, round(y * k)):0{digits}d};{fmt_lv(Y)}"


def xyY(XYZ):
    X, Y, Z = XYZ
    s = X + Y + Z
    return (X / s, Y / s, Y) if s > 0 else (0.0, 0.0, 0.0)


def from_xyY(x, y, Y):
    x, y = min(0.9, max(0.0001, x)), min(0.9, max(0.0001, y))
    return (x * Y / y, Y, max(0.0, 1 - x - y) * Y / y)


class CA100Emulator:
    def __init__(self, port, meter, baud=9600, prefix=True, log_path=None, echo=print, demo_serial=None,
                 digits=3, lead=0.0, holdback=False, dark_mean=1):
        if demo_serial is not None:
            self.ser = demo_serial
        else:
            import serial
            self.ser = serial.Serial(port, baud, bytesize=serial.SEVENBITS, parity=serial.PARITY_EVEN,
                                     stopbits=serial.STOPBITS_TWO, timeout=0.1)
        self.meter, self.prefix, self.echo = meter, prefix, echo
        self.digits = digits      # the BVM-D14H5J wants the manual's format: "P1 " + 3 digits
        self.holdback = holdback  # True: do not send the first reading after a patch change (the BVM quits: too slow)
        self.dark_mean = dark_mean  # >1: below 1 cd/m2 send the mean of this many readings (made the BVM hunt in circles: keep 1)
        self.lead = lead          # seconds to predict ahead from the last two readings (0 = off)
        self.log = open(log_path, "a", encoding="utf-8") if log_path else None
        self.remote = False
        self.mode = 0             # 0 xyLv, 1 TduvLv
        self.hold = False
        self.zero_done = False
        self.sync = "UNIV"
        self.channel, self.idname = 0, "VTGCAL"
        self.target = {}          # channel -> (x, y, Lv) from U
        self.last = None
        self.cts_seen = False
        self.running = False
        self.lock = threading.Lock()
        self._logq = None
        self.last_tx, self.last_text = 0.0, None
        self.stats = {"rx": 0, "tx": 0, "unknown": 0}

    # ------------------------------------------------------------- logging
    def _log(self, kind, text):
        # written by a separate thread: a slow disk or console must never sit between two serial lines
        # (a 1 s stall there once made the BVM give up with CONNECT ERROR)
        if self._logq is None:
            self._logq = queue.Queue()
            threading.Thread(target=self._log_writer, daemon=True).start()
        self._logq.put((datetime.now(), kind, text))

    def _log_writer(self):
        while True:
            ts, kind, text = self._logq.get()
            line = f"{ts:%H:%M:%S.%f}"[:-3] + f"  {kind:3s} {text}"
            try:
                if self.log:
                    self.log.write(line + "\n")
                    self.log.flush()
                self.echo("  " + line)
            except Exception:
                pass
            self._logq.task_done()

    # ------------------------------------------------------------- output
    def _cts(self):
        try:
            c = bool(self.ser.cts)
        except Exception:
            return True
        self.cts_seen = self.cts_seen or c
        return c

    def send(self, text, note=""):
        self.last_text = text       # the watchdog must never repeat an older value than the one going out
        # the real instrument only talks while the host holds CTS; if CTS was never seen high
        # (cable without the RTS wire), send anyway
        deadline = time.time() + 0.5
        while not self._cts() and self.cts_seen and time.time() < deadline:
            time.sleep(0.01)
        if self.cts_seen and not self._cts():
            self._log("--", f"host not ready (CTS low), dropped: {text}")
            return
        with self.lock:
            self.ser.write((text + "\r").encode("ascii"))
        self.last_tx = time.time()
        self.stats["tx"] += 1
        self._log("TX", text + note)

    def _watchdog(self, limit):
        """Keep-alive that does not depend on the main loop: the BVM gives up (CONNECT ERROR) about 1.1 s
        after the last line. If none went out for `limit` seconds in remote mode, send the last line again
        at once, without waiting for CTS (the BVM drops CTS for seconds at a time and tolerates that)."""
        while self.running:
            time.sleep(0.02)
            if not self.remote or self.hold or not self.last_text:
                continue
            gap = time.time() - self.last_tx
            if gap >= limit:
                with self.lock:
                    self.ser.write((self.last_text + "\r").encode("ascii"))
                self.last_tx = time.time()
                self.stats["tx"] += 1
                self._log("TX", self.last_text + f"   (watchdog: silent for {gap:.2f} s)")

    def status_string(self):
        mode = {0: "MODE:xyY     ", 1: "MODE:TduvY   "}.get(self.mode, "MODE:xyY     ")
        sync = f"SYNC:{self.sync:<4s}   "[:12]
        ch = f"CH{self.channel:02d}[{self.idname[:10]:<10s}]   "[:19]
        rng = "RANGE xy: 10%  Y: 10%   "[:24]
        lumi = "LUMI.:cd/m*m   "[:15]
        disp = "DISP-P:1   "[:11]
        out = "OUT-P:1        "[:14]
        return mode + sync + ch + rng + lumi + disp + out

    # ------------------------------------------------------------- input
    def handle(self, cmd):
        c = cmd.strip()
        if not c:
            return
        if not c[0].isalpha() or not c.isprintable():
            self._log("--", f"line noise ignored: {c!r} (the BVM sends this when it resets its port)")
            return
        self.stats["rx"] += 1
        self._log("RX", c)
        op, arg = c[0].upper(), c[1:].strip()
        if op == "F":
            self.remote = arg.startswith("1")
            self.acc, self.hist = self.acc[-1:], self.hist[-1:]     # the BVM puts up its own patch at START: no trend across that
        elif op == "I":
            self._log("--", "zero calibration requested (the ColorMunki needs none) - done")
            self.zero_done = True
        elif op == "M":
            if arg[:1] in ("0", "1"):
                self.mode = int(arg[:1])
            else:
                self._log("!!", f"display mode {c} (analyzer/RGB) is not emulated - staying in xyLv")
        elif op == "S":
            self.sync = {"0": "NTSC", "1": "PAL", "2": "EXT", "3": "UNIV"}.get(arg[:1], self.sync)
        elif op == "H":
            self.hold = arg.startswith("1")
            if self.hold and self.last:
                self.send(fmt_measurement(self.last, self.mode, self.prefix, self.digits))
        elif op == "Z":
            self.send(self.status_string())
        elif op == "K":
            chn = int(arg[:2]) if arg[:2].isdigit() else self.channel
            x, y, lv = self.target.get(chn, (0.313, 0.329, 100.0))
            self.send(f"CH{chn:02d} P1{'0' * 8}{'0' * 8} {round(x * 1000):03d};{round(y * 1000):03d};{fmt_lv(lv)}")
        elif op == "U":
            try:
                body = arg.strip("[] ")
                xs, ys, ls = body.split(":")
                val = lambda t: float(t) / 1000 if "." not in t else float(t)
                self.target[self.channel] = (val(xs), val(ys), float(ls))
            except ValueError:
                self._log("!!", f"could not read target in {c}")
        elif op == "C":
            if arg[:2].isdigit():
                self.channel = int(arg[:2])
        elif op == "N":
            if "[" in arg:
                self.idname = arg.split("[", 1)[1].split("]", 1)[0]
        elif op in "AOPLJERGBW":
            pass          # accepted, nothing to do for an emulated probe
        else:
            self.stats["unknown"] += 1
            self._log("??", f"unknown command {c!r} - please send this log to Claude")

    def _reader(self):
        buf = b""
        while self.running:
            try:
                data = self.ser.read(64)
            except Exception as e:
                self._log("!!", f"serial read error: {e}")
                time.sleep(0.5)
                continue
            if not data:
                continue
            buf += data
            while True:
                idx = [i for i in (buf.find(b"\r"), buf.find(b"\n")) if i >= 0]
                if not idx:
                    break
                i = min(idx)
                line, buf = buf[:i], buf[i + 1:]
                text = line.decode("ascii", "replace")
                if not text.strip():
                    continue
                for part in text.split("&"):
                    self.handle(part)
            if len(buf) > 300:
                self._log("!!", f"garbage without line end: {buf[:60]!r}")
                buf = b""

    # ------------------------------------------------------------- main loop
    def _meter_loop(self):
        """Measure continuously in the background; the BVM wants a line at least once a second."""
        while self.running:
            try:
                XYZ = self.meter.read()
            except Exception as e:
                self._log("!!", f"meter: {e}")
                time.sleep(1)
                continue
            now = time.time()
            x, y, Y = xyY(XYZ)
            self.last, self.last_time = XYZ, now
            self.readings += 1
            prev = self.acc[-1] if self.acc else None
            jump = prev is not None and abs(Y - prev[3]) > 0.3 * max(Y, prev[3]) + 0.05
            if jump and self.holdback and not self.skipped:
                # the patch changed while the meter was integrating: a mix of two patches, not sent
                self.skipped = True
                self._log("--", f"patch change, reading held back: x {x:.4f} y {y:.4f} Lv {Y:.2f}")
                continue
            if jump or self.skipped:
                if jump:
                    self._log("--", f"patch change: Lv {prev[3]:.2f} -> {Y:.2f}")
                self.acc, self.hist = [], []     # first clean reading of a new patch: no trend yet
            self.skipped = False
            self.acc = (self.acc + [(now, x, y, Y)])[-2:]
            self.hist = (self.hist + [(x, y, Y)])[-max(1, self.dark_mean):]
            self.fresh = True

    def _predicted(self, now):
        """The latest reading, moved along the trend of the last two to where the screen probably is now.
        A reading is the average over its integration time, so it is already old when it arrives."""
        t1, x1, y1, Y1 = self.acc[-1]
        if Y1 < 1.0 and self.hist:
            n = len(self.hist)
            return from_xyY(*(sum(h[i] for h in self.hist) / n for i in range(3)))
        if self.lead <= 0 or len(self.acc) < 2:
            return from_xyY(x1, y1, Y1)
        t0, x0, y0, Y0 = self.acc[0]
        if abs(Y1 - Y0) > 0.15 * max(Y1, Y0) + 0.02 or t1 - t0 > 4:
            return from_xyY(x1, y1, Y1)          # not the same patch: no trend to follow
        k = (min(now - t1, 1.0) + self.lead) / max(0.3, t1 - t0)
        lim = lambda d, m: max(-m, min(m, d))    # a prediction never strays far from what was measured
        return from_xyY(x1 + lim(k * (x1 - x0), 0.01), y1 + lim(k * (y1 - y0), 0.01),
                        Y1 + lim(k * (Y1 - Y0), 0.2 * Y1))

    def run(self, stop_check, always_stream=False, repeat=0.7):
        """Send a line for each fresh reading while in remote mode and every `repeat` seconds in between
        (the BVM gives up about 1.1 s after the last line; a real CA-100 sends several readings a second).
        stop_check() -> True ends."""
        self.running = True
        self.last_time, self.fresh, self.readings = 0.0, False, 0
        self.acc, self.hist, self.skipped = [], [], False
        threads = [threading.Thread(target=self._reader, daemon=True),
                   threading.Thread(target=self._meter_loop, daemon=True),
                   threading.Thread(target=self._watchdog, args=(repeat + 0.05,), daemon=True)]
        for t in threads:
            t.start()
        self._log("--", f"CA-100 emulator running: 7E2, {self.digits}-digit x/y, lead {self.lead} s, "
                        "waiting for the BVM (F1 = remote on)")
        last_send, last_note = 0.0, 0.0
        try:
            while not stop_check():
                time.sleep(0.02)
                now = time.time()
                if not self.acc:
                    continue
                if (self.remote or always_stream) and not self.hold:
                    if self.fresh or now - last_send >= repeat:
                        t1, x1, y1, Y1 = self.acc[-1]
                        tag = f"   (measured x {x1:.4f} y {y1:.4f} Lv {Y1:.2f}" + \
                              (")" if self.fresh else f", {now - t1:.1f} s ago)")
                        self.fresh = False
                        self.send(fmt_measurement(self._predicted(now), self.mode, self.prefix, self.digits), note=tag)
                        last_send = time.time()
                elif self.fresh and now - last_note >= 5:
                    self.fresh, last_note = False, now
                    t1, x1, y1, Y1 = self.acc[-1]
                    self.echo(f"  (reading x {x1:.4f} y {y1:.4f} Lv {Y1:.2f} - "
                              f"{'hold' if self.hold else 'not sent: BVM has not sent F1 yet'})")
        finally:
            self.running = False
            for t in threads:
                t.join(timeout=1)
            if self._logq is not None:
                self._logq.join()
            if self.log:
                self.log.close()
