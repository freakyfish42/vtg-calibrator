"""Windows helper for LiveMeter: type a key into another process's console.

spotread on Windows reads its keys from the console, not from stdin, so a hidden spotread can only be
told "take a reading" by putting a key event into its console. Usage: keyinject.py PID
Then every line received on stdin presses the space bar once in that console.
"""
import ctypes
import sys
from ctypes import wintypes


class KEY_EVENT_RECORD(ctypes.Structure):
    _fields_ = [("bKeyDown", wintypes.BOOL), ("wRepeatCount", wintypes.WORD), ("wVirtualKeyCode", wintypes.WORD),
                ("wVirtualScanCode", wintypes.WORD), ("uChar", wintypes.WCHAR), ("dwControlKeyState", wintypes.DWORD)]


class INPUT_RECORD(ctypes.Structure):
    _fields_ = [("EventType", wintypes.WORD), ("_pad", wintypes.WORD), ("Event", KEY_EVENT_RECORD)]


def main():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.FreeConsole()
    if not k32.AttachConsole(int(sys.argv[1])):
        sys.stderr.write(f"AttachConsole failed {ctypes.get_last_error()}\n")
        sys.exit(2)
    h = k32.CreateFileW("CONIN$", 0xC0000000, 3, None, 3, 0, None)
    for _ in sys.stdin:
        recs = (INPUT_RECORD * 2)()
        for i, down in enumerate((1, 0)):
            recs[i].EventType = 1
            recs[i].Event = KEY_EVENT_RECORD(down, 1, 0x20, 0, " ", 0)
        k32.WriteConsoleInputW(h, recs, 2, ctypes.byref(wintypes.DWORD()))


if __name__ == "__main__":
    main()
