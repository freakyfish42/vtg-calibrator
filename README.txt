VTG Calibrator - guided CRT calibration, one profile per TV/monitor
===========================================================================

ONE-TIME SETUP (Windows laptop)
1. Install Python: open PowerShell and run   winget install Python.Python.3.12
   (or download from python.org - tick "Add python.exe to PATH").
2. In PowerShell:   pip install pyserial
3. Download ArgyllCMS for Windows (64-bit zip) from https://www.argyllcms.com/
   and unzip it to C:\  (you get e.g. C:\Argyll_V3.3.0\bin\spotread.exe).
   HCFR already installed the meter driver, so the ColorMunki should just work.
4. Put this folder (vtgcal.py) anywhere, e.g. Documents\vtg-calibrator.

HOOKUP
- VTG RGB output -> SCART on the TV (as you do now). On the VTG front panel pick
  the 480i / 60 Hz video rate ("NTSC" or "NTSC 0 IRE (JPN)").
- USB-serial adapter -> VTG RS-232 port, directly or with a normal straight-through
  DB9 extension (the VTG transmits on pin 2, so no null-modem is needed).
- ColorMunki -> laptop USB, hanging on the middle of the screen.
- CLOSE HCFR first - only one program can use the meter at a time.

RUN
  cd Documents\vtg-calibrator
  python vtgcal.py            (first run asks for the COM port and spotread.exe)
  python vtgcal.py --demo     (try it without any hardware)

PROFILES (one per set)
  First start: create a profile. Pick a template:
    1. Bang & Olufsen BeoVision 3-28 - from its service manual: BLACK OFFSET R/G
       + R-DR/B-DR (there is no blue black offset; the tool compensates with G).
    2. Generic numbered service menu (R/B cutoff + R/B drive)
    3. Sony BVM-D / PVM with menu white balance (R/B BIAS + R/B GAIN, 20%/100%
       windows like Sony's own procedure)
    4. Sony PVM/BVM with screwdriver pots (BKG/GAIN) - live bars instead of numbers
  Each profile keeps: white point (D65/D93/custom), target cd/m2, gamma, sync,
  which VTG rate to pick, control names and limits, the original service
  values (backup), what it has learned about that set, and its reports.
  Menu "p" switches set. The last used one opens automatically.
  Tip: put the control ranges in Settings -> limits (e.g. rc:0-15,rd:0-63);
  then it never suggests a value the set can't take.

ORDER
  1. Test connection   - first time only. If the TV does not show a white box
                         in a black screen, tell Claude what the screen shows.
  2. Black level       - by eye, with the PLUGE pattern.
  3. Peak white        - type the current Contrast value once; it measures,
                         says e.g. "Contrast 50 -> 54", you set it, press Enter.
  4. White balance     - type the current service values once (saved as a
                         backup). Each round it measures and prints exactly
                         what to set, e.g. "R-DR 39 -> 42 (+3)".
                         Set them, press Enter (or type what you really set,
                         e.g. "rc 30 bd+1"; codes rc gc bc = R/G/B cutoff/bias/offset, rd gd bd = drive/gain). It learns how YOUR TV responds
                         from every change, so expect 4-5 rounds the first
                         time and fewer later (the learning is saved).
                         "o" shows the original values if you want to go back.
  5. Full report       - saved in the reports folder, ends with WHAT TO DO NEXT.

MORE TOOLS (menu)
  Warm-up monitor  - measures white every minute and says when the tube is stable.
  Chroma / Phase   - for component / S-video / composite inputs: hold the meter on
                     the grey, cyan, magenta and blue SMPTE bars; it tells you the
                     Chroma and Phase settings ("blue-only" method, measured).
  BVM probe mode   - EXPERIMENTAL. The laptop pretends to be a Minolta CA-100 probe
                     so a Sony BVM-D runs its own automatic white balance with the
                     ColorMunki. Needs a USB-serial adapter wired to the BVM's
                     OPTION connector (pinout shown in the program; leave pin 7
                     +5 V unconnected). Every byte the BVM sends is logged to
                     probe-log-*.txt - send that file to Claude if it doesn't work.
  HTML report      - every Full report also saves an .html with charts and opens it.
  Automatic white balance - EXPERIMENTAL. The same rounds as Step 3, but instead of
                     you typing the values, it sends the gain/bias changes to the set
                     through its service/remote port and measures again until it is in
                     tolerance, then checks the whole greyscale (dE, gamma, white point,
                     cd/m2) against the profile's targets.
                     DRY RUN (the default) only logs what it would send. SERIAL needs the
                     set's command format in Settings -> service_cmd (e.g. {code}={value}\r)
                     and service_codes (e.g. rd:RGAIN,bd:BGAIN); the BVM's own format is not
                     known yet. Safety: limits, max_change (never further than this from
                     the original values), max_rounds, and it stops if the error grows twice
                     in a row or stops shrinking. Every command is logged to service-log-*.txt.
                     python vtgcal.py --auto-sim   runs it once on a simulated BVM.

CRT ACCURACY
  Meter correction from phosphors (menu): measures full red, green and blue and
  maps them onto the known phosphor colours (SMPTE-C / EBU / Rec.709 / your own),
  keeping the measured brightness. Make it once on the most trusted set (the BVM),
  cross-check against its factory D65/D93 white, then copy it to similar sets.
  "Test connection" lists the display types your ColorMunki offers. Use the CRT /
  refresh one. If you have a CRT .ccss correction file, set it per TV under
  Settings -> ccss.

Write down the original service menu values before you change anything.
Settings (menu "s") are per profile: white point, gamma, white_target, the two
grey levels used for white balance, tolerance, which controls you adjust, their
names and limits. Laptop settings (COM port, spotread, display_type r = CRT
mode) are shared by all profiles.

TESTS
  pip install pytest
  python -m pytest tests
