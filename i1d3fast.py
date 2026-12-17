"""Direct USB driver for the X-Rite i1Display Pro / ColorMunki Display (i1d3 family).

Talks to the meter over Windows HID with ctypes (no extra packages), so readings can use a
short fixed integration time instead of going through spotread.

Protocol knowledge (command codes, unlock challenge/response, EEPROM layout, frequency
measurement, the default sensor-to-XYZ calibration) comes from ArgyllCMS spectro/i1d3.c
by Graeme W. Gill (GPL v2 or later / AGPL v3). This file is an independent Python
implementation; decide licensing with that in mind before publishing.

Usage:
    m = FastMeter(inttime=0.2, ccss=None)   # opens on first read(), unlocks, reads calibration
    X, Y, Z = m.read()                      # cd/m2
    m.close()
The class has the same read()/close() interface as vtgcal.LiveMeter, so ca100 can use it.
Never writes to the meter's EEPROM: only read commands are implemented.
"""
import ctypes, struct, threading, time
from ctypes import wintypes

import numpy as np

VID = 0x0765
PIDS = (0x5020, 0x5021)
CLK = 12e6

# ---------------------------------------------------------------- Windows HID via ctypes
_hid = ctypes.WinDLL("hid")
_setup = ctypes.WinDLL("setupapi", use_last_error=True)
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("InterfaceClassGuid", GUID), ("Flags", wintypes.DWORD),
                ("Reserved", ctypes.c_void_p)]


class HIDD_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Size", wintypes.ULONG), ("VendorID", wintypes.USHORT), ("ProductID", wintypes.USHORT),
                ("VersionNumber", wintypes.USHORT)]


class OVERLAPPED(ctypes.Structure):
    _fields_ = [("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p), ("Offset", wintypes.DWORD),
                ("OffsetHigh", wintypes.DWORD), ("hEvent", wintypes.HANDLE)]


_setup.SetupDiGetClassDevsW.restype = wintypes.HANDLE
_setup.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD]
_setup.SetupDiEnumDeviceInterfaces.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(GUID),
                                               wintypes.DWORD, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA)]
_setup.SetupDiGetDeviceInterfaceDetailW.argtypes = [wintypes.HANDLE, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA),
                                                    ctypes.c_void_p, wintypes.DWORD,
                                                    ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
_setup.SetupDiDestroyDeviceInfoList.argtypes = [wintypes.HANDLE]
_k32.CreateFileW.restype = wintypes.HANDLE
_k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                             wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
_k32.CreateEventW.restype = wintypes.HANDLE
_k32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
_k32.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                           ctypes.POINTER(OVERLAPPED)]
_k32.ReadFile.argtypes = _k32.WriteFile.argtypes
_k32.GetOverlappedResult.argtypes = [wintypes.HANDLE, ctypes.POINTER(OVERLAPPED), ctypes.POINTER(wintypes.DWORD),
                                     wintypes.BOOL]
_k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_k32.CancelIo.argtypes = [wintypes.HANDLE]
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.ResetEvent.argtypes = [wintypes.HANDLE]
_hid.HidD_GetAttributes.argtypes = [wintypes.HANDLE, ctypes.POINTER(HIDD_ATTRIBUTES)]
INVALID = wintypes.HANDLE(-1).value


def find_paths():
    guid = GUID()
    _hid.HidD_GetHidGuid(ctypes.byref(guid))
    info = _setup.SetupDiGetClassDevsW(ctypes.byref(guid), None, None, 0x12)  # PRESENT | DEVICEINTERFACE
    out = []
    try:
        i = 0
        while True:
            did = SP_DEVICE_INTERFACE_DATA(); did.cbSize = ctypes.sizeof(did)
            if not _setup.SetupDiEnumDeviceInterfaces(info, None, ctypes.byref(guid), i, ctypes.byref(did)):
                break
            i += 1
            need = wintypes.DWORD()
            _setup.SetupDiGetDeviceInterfaceDetailW(info, ctypes.byref(did), None, 0, ctypes.byref(need), None)
            buf = ctypes.create_string_buffer(need.value)
            ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD))[0] = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
            if not _setup.SetupDiGetDeviceInterfaceDetailW(info, ctypes.byref(did), buf, need, None, None):
                continue
            path = ctypes.wstring_at(ctypes.addressof(buf) + 4)
            h = _k32.CreateFileW(path, 0, 3, None, 3, 0, None)
            if h == INVALID:
                continue
            a = HIDD_ATTRIBUTES(); a.Size = ctypes.sizeof(a)
            ok = _hid.HidD_GetAttributes(h, ctypes.byref(a))
            _k32.CloseHandle(h)
            if ok and a.VendorID == VID and a.ProductID in PIDS:
                out.append(path)
    finally:
        _setup.SetupDiDestroyDeviceInfoList(info)
    return out


class HidDev:
    def __init__(self, path):
        self.h = _k32.CreateFileW(path, 0xC0000000, 3, None, 3, 0x40000000, None)  # RW, overlapped
        if self.h == INVALID:
            raise OSError(f"cannot open meter (error {ctypes.get_last_error()}); is another program using it?")
        self.ev = _k32.CreateEventW(None, True, False, None)

    def _io(self, fn, buf, timeout):
        ov = OVERLAPPED(); ov.hEvent = self.ev
        _k32.ResetEvent(self.ev)
        n = wintypes.DWORD()
        if not fn(self.h, buf, len(buf), ctypes.byref(n), ctypes.byref(ov)):
            if ctypes.get_last_error() != 997:  # ERROR_IO_PENDING
                raise OSError(f"HID I/O failed ({ctypes.get_last_error()})")
            if _k32.WaitForSingleObject(self.ev, int(timeout * 1000)) != 0:
                _k32.CancelIo(self.h)
                _k32.GetOverlappedResult(self.h, ctypes.byref(ov), ctypes.byref(n), True)
                raise TimeoutError("meter did not answer in time")
            if not _k32.GetOverlappedResult(self.h, ctypes.byref(ov), ctypes.byref(n), False):
                raise OSError(f"HID I/O failed ({ctypes.get_last_error()})")
        return n.value

    def write(self, data64, timeout=1.0):
        buf = (ctypes.c_ubyte * 65)(0, *data64)  # report id 0 + 64 bytes
        self._io(_k32.WriteFile, buf, timeout)

    def read(self, timeout=1.0):
        buf = (ctypes.c_ubyte * 65)()
        n = self._io(_k32.ReadFile, buf, timeout)
        return bytes(buf)[1:n]

    def close(self):
        if self.h not in (None, INVALID):
            _k32.CloseHandle(self.h); _k32.CloseHandle(self.ev)
            self.h = None


# ---------------------------------------------------------------- i1d3 protocol (read-only)
class I1D3Error(RuntimeError):
    pass


class I1D3:
    GETINFO, STATUS, PRODNAME, PRODTYPE, FIRMVER, FIRMDATE, LOCKED = 0x0000, 0x0001, 0x0010, 0x0011, 0x0012, 0x0013, 0x0020
    FREQMEAS, PERIODMEAS, READINTEE, READEXTEE, GETDIFF, LOCKCHAL, LOCKRESP = 0x0100, 0x0200, 0x0800, 0x1200, 0x9400, 0x9900, 0x9A00
    KEYS = [("i1Display3", (0xE9622E9F, 0x8D63E133)), ("ColorMunki Display", (0xE01E6E0A, 0x257462DE))]

    def __init__(self, path=None, wait=20.0):
        """Open the first meter found. After another program (e.g. spotread) closes the meter it
        re-enumerates on USB for a few seconds, so keep retrying for up to `wait` seconds."""
        self.lock = threading.Lock()
        deadline = time.time() + wait
        while True:
            self.dev = None
            try:
                paths = [path] if path else find_paths()
                if not paths:
                    raise I1D3Error("no i1Display Pro / ColorMunki Display found on USB")
                self.dev = HidDev(paths[0])
                self._init()
                return
            except (OSError, I1D3Error, TimeoutError):
                if self.dev:
                    self.dev.close()
                if time.time() > deadline:
                    raise
                time.sleep(1.0)

    def cmd(self, cc, payload=b"", timeout=1.0):
        send = bytearray(64)
        send[0] = (cc >> 8) & 0xFF
        if send[0] == 0:
            send[1] = cc & 0xFF
        if send[0] and payload:  # parameters start at byte 1 for the non-zero major commands
            send[1:1 + len(payload)] = payload
        with self.lock:
            self.dev.write(send, timeout)
            r = self.dev.read(timeout)
        if len(r) < 64:
            raise I1D3Error(f"short reply ({len(r)} bytes) to command 0x{cc:04x}")
        if r[0] != 0:
            raise I1D3Error(f"meter returned error 0x{r[0]:02x} to command 0x{cc:04x}"
                            + (" (no light / too dark)" if r[0] == 0x83 else ""))
        if cc != self.GETDIFF and r[1] != send[0]:
            raise I1D3Error(f"reply does not echo command 0x{cc:04x}")
        return r

    def _str(self, cc):
        return self.cmd(cc)[2:].split(b"\0")[0].decode("ascii", "replace")

    def locked(self):
        r = self.cmd(self.LOCKED)
        return not (r[2] != 0 or r[3] == 0)

    @staticmethod
    def _unlock_response(key, c):
        M = 0xFFFFFFFF
        sc = [(c[3] ^ c[35 + i]) & 0xFF for i in range(8)]
        ci0 = (sc[3] << 24) + (sc[0] << 16) + (sc[4] << 8) + sc[6]
        ci1 = (sc[1] << 24) + (sc[7] << 16) + (sc[2] << 8) + sc[5]
        nk0, nk1 = (-key[0]) & M, (-key[1]) & M
        co0 = (nk0 - ci1) & M
        co1 = (nk1 - ci0) & M
        co2 = (ci1 * nk0) & M
        co3 = (ci0 * nk1) & M
        s = sum(sc) + sum((nk0 >> sh) & 0xFF for sh in (0, 8, 16, 24)) + sum((nk1 >> sh) & 0xFF for sh in (0, 8, 16, 24))
        s0, s1 = s & 0xFF, (s >> 8) & 0xFF
        b = lambda v, sh: (v >> sh) & 0xFF
        sr = [b(co0, 16) + s0, b(co2, 8) - s1, b(co3, 0) + s1, b(co1, 16) + s0,
              b(co2, 16) - s1, b(co3, 16) - s0, b(co1, 24) - s0, b(co0, 0) - s1,
              b(co3, 8) + s0, b(co2, 24) - s1, b(co0, 8) + s0, b(co1, 8) - s1,
              b(co1, 0) + s1, b(co3, 24) + s1, b(co2, 0) + s0, b(co0, 24) - s0]
        r = bytearray(64)
        for i in range(16):
            r[24 + i] = (c[2] ^ (sr[i] & 0xFF)) & 0xFF
        return bytes(r)

    def _unlock(self):
        for name, key in self.KEYS:
            chal = self.cmd(self.LOCKCHAL)
            r = self.cmd(self.LOCKRESP, self._unlock_response(key, chal)[1:])
            if r[2] == 0x77 and not self.locked():
                return name
        raise I1D3Error("unlock failed with the known keys")

    def read_int_ee(self, addr, n):
        out = bytearray()
        while n > 0:
            ll = min(60, n)
            r = self.cmd(self.READINTEE, bytes([addr, ll]))
            out += r[4:4 + ll]; addr += ll; n -= ll
        return bytes(out)

    def read_ext_ee(self, addr, n):
        out = bytearray()
        while n > 0:
            ll = min(59, n)
            r = self.cmd(self.READEXTEE, bytes([(addr >> 8) & 0xFF, addr & 0xFF, ll]))
            out += r[5:5 + ll]; addr += ll; n -= ll
        return bytes(out)

    def _init(self):
        st = self.cmd(self.STATUS)
        if not (st[2] != 0 or struct.unpack_from("<H", st, 3)[0] >= 5):
            raise I1D3Error("meter reports bad status")
        self.prod_name = self._str(self.PRODNAME)
        self.prod_type = struct.unpack_from("<H", self.cmd(self.PRODTYPE), 3)[0]
        self.firm_ver = self._str(self.FIRMVER)
        self.unlocked_as = None
        if self.locked():
            self.unlocked_as = self._unlock()
        ie = self.read_int_ee(0, 256)
        self.serial = ie[0x10:0x24].split(b"\0")[0].decode("ascii", "replace")
        self.vers = ie[0x2C:0x36].split(b"\0")[0].decode("ascii", "replace")
        # black level offsets in Hz (ArgyllCMS only applies the first one; we keep all three)
        self.black = [0.0 if v == 0xFFFFFFFF else v / 6e6 for v in struct.unpack_from("<3I", ie, 4)]
        ee = self.read_ext_ee(0, 8192)
        self.sens = np.array([struct.unpack_from("<351f", ee, 0x26 + j * 1404) for j in range(3)]) / 1000.0
        self.ee_checksum_ok = (sum(ee[4:0x179A]) & 0xFFFF) == struct.unpack_from("<H", ee, 2)[0] or \
                              (sum(ee[4:0x178E]) & 0xFFFF) == struct.unpack_from("<H", ee, 2)[0]

    def diffuser_on(self):
        """True if the ambient diffuser is over the lens (then emissive readings are wrong)."""
        return self.cmd(self.GETDIFF)[1] != 0

    def freq(self, inttime):
        """Sensor frequencies in Hz (black subtracted) over a fixed integration time."""
        clks = int(inttime * CLK + 0.5)
        p = bytearray(22); p[0:4] = struct.pack("<I", clks)
        r = self.cmd(self.FREQMEAS, bytes(p), timeout=inttime + 5.0)
        t = clks / CLK
        counts = np.array(struct.unpack_from("<3I", r, 2), float) + 0.5
        hz = 0.5 * counts / t - np.array(self.black)
        return np.clip(hz, 0.0, None)

    def period(self, edges, mask=7, timeout=15.0):
        """Sensor frequencies in Hz (black subtracted) from the time taken for `edges` transitions per channel.
        Precise at low light, where a frequency count over a short time has too few edges."""
        p = bytearray(8)
        p[0:6] = struct.pack("<3H", *[max(2, min(65534, int(e) & ~1)) for e in edges])
        p[6] = mask
        try:
            r = self.cmd(self.PERIODMEAS, bytes(p), timeout=timeout)
        except I1D3Error as e:
            if "0x83" in str(e):          # no edges at all within the meter's own timeout: no light
                return np.zeros(3)
            raise
        clocks = np.array(struct.unpack_from("<3I", r, 2), float)
        e = np.array([max(2, min(65534, int(v) & ~1)) for v in edges], float)
        hz = np.where(clocks > 0, CLK * 0.5 * e / np.maximum(clocks, 1), 0.0) - np.array(self.black)
        return np.clip(hz, 0.0, None)

    MIN_EDGES = 200     # below this many counted edges per channel a frequency count is too coarse

    def measure(self, inttime=0.2):
        """Adaptive raw reading in Hz: a frequency count over `inttime` on bright patches; a period
        measurement (about `inttime` long per channel) on dim ones. Remembers the last level, so a
        steady dim patch costs one command, not two."""
        last = getattr(self, "_last_hz", None)
        dim = lambda hz: np.any((2 * hz * inttime < self.MIN_EDGES) & (hz > 0.5))
        if last is None or not dim(last):
            hz = self.freq(inttime)
            if not dim(hz):
                self._last_hz = hz
                return hz
            last = hz
        edges = 2 * np.maximum(last, 0.5) * inttime
        mask = sum(1 << i for i in range(3) if last[i] > 0.5) or 7
        hz = self.period(edges, mask)
        hz = np.where([(mask >> i) & 1 for i in range(3)], hz, 0.0)
        self._last_hz = hz
        return hz

    def close(self):
        self.dev.close()


class CRTDev(I1D3):
    """Measurement for a CRT (the variant that completed the BVM-D14H5J auto white balance).
    Bright patches: a frequency count over a whole number of frames (6 frames = 0.1001 s at 59.94 Hz),
    so the CRT's light pulses are never cut at a random phase (a plain 0.2 s count jumped by 20 %).
    Dim patches (any channel under MIN_EDGES edges in that count): period mode sized from the last
    level so every channel times about PERIOD_T seconds and at least 2 edge pairs. Checked against
    spotread on 2.1, 0.43 and 0.13 cd/m2 fields: within 0.002 in x, y. Do not replace the period mode
    by 1 s counts on very dark patches: those read green and made the BVM run to REGISTER LIMIT."""
    FRAME = 1 / 59.94
    COUNT_T = 6 * FRAME
    MIN_EDGES = 50
    PERIOD_T = 1.0               # below about 1 cd/m2
    PERIOD_T_BRIGHT = 0.5        # weakest channel at 12 Hz or more (about 1 cd/m2 and up)
    MIN_PERIOD_EDGES = 4

    def measure(self, inttime=None):
        last = getattr(self, "_last_hz", None)
        if last is None or np.min(2 * last * self.COUNT_T) >= self.MIN_EDGES:
            hz = self.freq(self.COUNT_T)
            if np.min(2 * hz * self.COUNT_T) >= self.MIN_EDGES:
                self._last_hz = hz
                return hz
            last = hz
        T = self.PERIOD_T_BRIGHT if np.min(last) >= 12 else self.PERIOD_T
        edges = [max(self.MIN_PERIOD_EDGES, 2 * round(max(h, 0.25) * T)) for h in last]
        hz = self.period(edges, 7, timeout=T * 4 + 20)
        if np.min(2 * hz * self.COUNT_T) >= self.MIN_EDGES:
            # bright enough for a count on every channel: the patch changed during the period
            # measurement (sized for the dark patch, it gives nonsense then), so measure again
            hz = self.freq(self.COUNT_T)
        self._last_hz = hz
        return hz


# ---------------------------------------------------------------- calibration (sensor Hz -> XYZ cd/m2)
# CIE 1931 2-degree colour matching functions, 380-730 nm at 5 nm (CIE_xyz_1931_2deg.csv), interpolated to 1 nm
_CMF5 = np.array([
    [.001368, .002236, .004243, .00765, .01431, .02319, .04351, .07763, .13438, .21477, .2839, .3285, .34828, .34806,
     .3362, .3187, .2908, .2511, .19536, .1421, .09564, .05795001, .03201, .0147, .0049, .0024, .0093, .0291, .06327,
     .1096, .1655, .2257499, .2904, .3597, .4334499, .5120501, .5945, .6784, .7621, .8425, .9163, .9786, 1.0263, 1.0567,
     1.0622, 1.0456, 1.0026, .9384, .8544499, .7514, .6424, .5419, .4479, .3608, .2835, .2187, .1649, .1212, .0874,
     .0636, .04677, .0329, .0227, .01584, .01135916, .008110916, .005790346, .004109457, .002899327, .00204919, .001439971],
    [.000039, .000064, .00012, .000217, .000396, .00064, .00121, .00218, .004, .0073, .0116, .01684, .023, .0298, .038,
     .048, .06, .0739, .09098, .1126, .13902, .1693, .20802, .2586, .323, .4073, .503, .6082, .71, .7932, .862, .9148501,
     .954, .9803, .9949501, 1.0, .995, .9786, .952, .9154, .87, .8163, .757, .6949, .631, .5668, .503, .4412, .381, .321,
     .265, .217, .175, .1382, .107, .0816, .061, .04458, .032, .0232, .017, .01192, .00821, .005723, .004102, .002929,
     .002091, .001484, .001047, .00074, .00052],
    [.006450001, .01054999, .02005001, .03621, .06785001, .1102, .2074, .3713, .6456, 1.0390501, 1.3856, 1.62296, 1.74706,
     1.7826, 1.77211, 1.7441, 1.6692, 1.5281, 1.28764, 1.0419, .8129501, .6162, .46518, .3533, .272, .2123, .1582, .1117,
     .07824999, .05725001, .04216, .02984, .0203, .0134, .008749999, .005749999, .0039, .002749999, .0021, .0018,
     .001650001, .0014, .0011, .001, .0008, .0006, .00034, .00024, .00019, .0001, .00004999999, .00003, .00002, .00001]
    + [0.0] * 17])
assert _CMF5.shape == (3, 71)
_WL = np.arange(380, 731)
CMF = np.array([np.interp(_WL, np.arange(380, 731, 5), c) for c in _CMF5])


def default_matrix(sens):
    """ArgyllCMS's default 'MIbLSr' calibration: the 3x3 matrix that is exact for the sensors' own curves."""
    X = 0.683002 * CMF @ sens.T      # XYZ of each sensor curve (columns)
    R = sens @ sens.T                # sensor response to each sensor curve (columns)
    return X @ np.linalg.inv(R)


def read_ccss(path):
    """Spectral samples from an ArgyllCMS .ccss file, resampled to 380-730 nm at 1 nm."""
    lines = open(path, encoding="ascii", errors="replace").read().split("\n")
    fields = data = None
    samples = []
    for i, ln in enumerate(lines):
        t = ln.split()
        if t[:1] == ["BEGIN_DATA_FORMAT"]:
            fields = lines[i + 1].split()
        elif t[:1] == ["BEGIN_DATA"]:
            data = True
        elif t[:1] == ["END_DATA"]:
            data = False
        elif data and t:
            samples.append([float(v) for v in t])
    wl = [float(f.split("_")[1]) for f in fields if f.startswith("SPEC_")]
    idx = [k for k, f in enumerate(fields) if f.startswith("SPEC_")]
    return np.array([np.interp(_WL, wl, [s[k] for k in idx], left=0, right=0) for s in samples])


def ccss_matrix(sens, samples):
    """Least-squares sensor->XYZ matrix for a set of display spectra (as ArgyllCMS does with -X file.ccss)."""
    X = 0.683002 * samples @ CMF.T   # n x 3
    R = samples @ sens.T             # n x 3
    return np.linalg.lstsq(R, X, rcond=None)[0].T


# ---------------------------------------------------------------- vtgcal-compatible meter
class FastMeter:
    """Drop-in for vtgcal.LiveMeter: read() -> (X, Y, Z) in cd/m2, close().
    `ccss`: optional ArgyllCMS .ccss file (e.g. ref/CRT.ccss) used to build the sensor matrix, like spotread -X.
    `matrix`: optional 3x3 correction applied after (same meaning as vtgcal's Meter.matrix).
    `inttime`: seconds of light per reading; dim patches switch to period measurement automatically."""

    def __init__(self, inttime=0.2, ccss=None, matrix=None, crt=False):
        self.inttime, self.ccss, self.matrix = inttime, ccss, matrix
        self.crt = crt              # True: frame-locked CRTDev measurement (use this on the BVM)
        self.dev, self._cal_for = None, ()

    def _open(self):
        if self.dev is None:
            self.dev = CRTDev() if self.crt else I1D3()
            if self.dev.diffuser_on():
                self.close()
                raise RuntimeError("swing the white diffuser off the meter's lens")
        if self._cal_for != (self.ccss,):
            self.M = ccss_matrix(self.dev.sens, read_ccss(self.ccss)) if self.ccss else default_matrix(self.dev.sens)
            self._cal_for = (self.ccss,)

    def read(self, timeout=40):
        try:
            self._open()
            X = self.M @ self.dev.measure(self.inttime)
        except (OSError, I1D3Error, TimeoutError) as e:
            self.close()
            raise RuntimeError(f"meter: {e}")
        X = tuple(max(0.0, float(v)) for v in X)
        if self.matrix is not None:
            X = tuple(float(v) for v in np.asarray(self.matrix, float) @ np.array(X))
        return X

    def close(self):
        if self.dev is not None:
            self.dev.close()
            self.dev = None


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Read the i1Display Pro / ColorMunki Display directly")
    ap.add_argument("-t", type=float, default=0.2, help="integration time in seconds (default 0.2)")
    ap.add_argument("-n", type=int, default=5, help="number of readings")
    ap.add_argument("-X", help="ArgyllCMS .ccss correction file")
    ap.add_argument("--crt", action="store_true", help="frame-locked measurement for a CRT")
    a = ap.parse_args()
    m = FastMeter(a.t, a.X, crt=a.crt)
    try:
        for _ in range(a.n):
            t0 = time.time()
            X, Y, Z = m.read()
            s = (X + Y + Z) or 1
            print(f"XYZ {X:9.4f} {Y:9.4f} {Z:9.4f}   x {X / s:.4f} y {Y / s:.4f}  Lv {Y:8.3f}   ({time.time() - t0:.2f} s)")
    finally:
        m.close()
