"""Run the BVM's own auto white balance with a ColorMunki Display / i1Display Pro as the probe.

The PC answers on the OPTION-port cable as a Minolta CA-100 (ca100.py) and measures with the direct
USB driver (i1d3fast.py, Windows). This is the setup that ended in "PROCEDURE COMPLETE" on a
BVM-D14H5J; see docs/bvm-option-cable.md for the cable, the menu settings and what to expect.

    python bvm_probe.py COM3 --ccss "C:\\...\\Argyll\\ref\\CRT.ccss" --log probe.txt

Start this first, then press START in the BVM's PROBE menu. Ctrl+C ends it.
"""
import argparse
import time

import ca100
import i1d3fast


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("port", help="serial port of the OPTION-port cable, e.g. COM3")
    ap.add_argument("--ccss", help="ArgyllCMS CRT.ccss (recommended)")
    ap.add_argument("--log", help="write the serial log to this file")
    a = ap.parse_args()
    meter = i1d3fast.FastMeter(i1d3fast.CRTDev.COUNT_T, ccss=a.ccss, crt=True)
    emu = ca100.CA100Emulator(a.port, meter, log_path=a.log)   # defaults: "P1 xxx;yyy;Lv", no prediction
    print(time.strftime("%H:%M:%S"), "listening - press START on the BVM (Ctrl+C to stop)", flush=True)
    try:
        emu.run(stop_check=lambda: False)                      # a line at least every 0.7 s, with watchdog
    except KeyboardInterrupt:
        pass
    finally:
        meter.close()


if __name__ == "__main__":
    main()
