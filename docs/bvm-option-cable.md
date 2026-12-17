# PC to Sony BVM-D14H5J cable (OPTION port, for BVM probe mode)

This cable lets the laptop talk to the BVM's own automatic white balance. In
"BVM probe mode" (`python vtgcal.py`, menu "BVM probe mode") the laptop pretends
to be a Minolta CA-100 colour probe and answers with ColorMunki readings, so the
BVM adjusts its own BIAS and GAIN.

## Which port

The BVM-D14H5J has four control connectors. Only one is used here.

| Connector | Type | What it is | Use it? |
|---|---|---|---|
| **OPTION** (front of the monitor) | Mini-DIN 8-pin, female on the monitor | Colour probe (BKM-14L, or a third-party probe through a cable) and BKM-11R control unit | **Yes, this one** |
| SERIAL REMOTE IN / OUT (rear) | D-sub 9-pin female | RS-485 bus for BKM-10R/BVM remote control | No |
| PARALLEL REMOTE 1 (rear) | D-sub 9-pin | Contact closures (input select, tally, underscan, 16:9...) | No |
| PARALLEL REMOTE 2 (rear) | Modular 6-pin | Contact closures | No |

The D14**H5** has no CONTROL UNIT connector (that is the H1 model with the
attached control panel).

## What you need

1. **A USB to RS-232 adapter with a DB9 male plug and real RS-232 voltages**
   (about plus/minus 5 to 12 V), with the CTS line wired. Any FTDI FT232R or
   Prolific PL2303 based "USB to RS232 DB9" cable is fine.
   Do **not** use a bare 3.3 V / 5 V "TTL" board (CP2102, CH340, FTDI breakout
   with header pins): Sony connects the real CA-100 with a plain passive cable,
   and the CA-100 has a normal RS-232C port, so the OPTION port speaks RS-232
   levels (see the multimeter check below to confirm on your set).
2. **A Mini-DIN 8-pin male plug with wires** (a "mini DIN 8 male pigtail", or
   cut an old Mac serial / printer cable; check every wire with a meter, cable
   colours are not standard).
3. **A DB9 female plug or screw-terminal breakout** to fit the adapter's DB9 male.
4. A multimeter. Optional: heat-shrink, a small box or hood.

The BVM end and the PC end are both short, so a cable of 1 to 3 m is plenty.

## Pinout

Sony's operation manual (BVM-D9/D14, and the BVM-D20F1U and BVM-14F5U manuals,
which show the same table) gives this for the probe cable's Mini-DIN 8 plug:

| Mini-DIN pin | Signal (BVM side) |
|---|---|
| 1 | not connected |
| 2 | not connected |
| 3 | RTS (BVM says "send me readings") |
| 4 | GND |
| 5 | not connected |
| 6 | TXD (BVM transmits) |
| 7 | **+5 V out (powers the BKM-14L probe)** |
| 8 | RXD (BVM receives) |

The CA-100 end of Sony's cable is a D-sub 25 with TXD 2, RXD 3, RTS 4, CTS 5,
GND 7, so the cable crosses TX/RX and feeds the BVM's RTS into the probe's CTS.
The laptop takes the probe's place, so the wiring to the adapter's DB9 is:

| Adapter DB9 pin (PC) | Direction | Mini-DIN 8 pin (BVM) |
|---|---|---|
| 2 RXD | receives from | 6 TXD |
| 3 TXD | sends to | 8 RXD |
| 5 GND | joined to | 4 GND |
| 8 CTS | receives from | 3 RTS |
| everything else | not connected | 1, 2, 5, **7 (+5 V)** not connected |

**Never connect Mini-DIN pin 7.** It is a live +5 V supply; touching it to
ground or to an RS-232 line can damage the BVM or the adapter. Cut that wire
short and insulate it.

The CTS wire is recommended but not essential: if it is missing,
`ca100.py` notices that CTS never goes high and sends the readings anyway.

### Finding pin numbers on the plug

Mini-DIN pin numbers are tiny and diagrams are easy to read mirrored (plug
face vs. socket face vs. solder side). Do not trust a picture: if the pins are
not numbered on the moulding, use the BVM socket itself. With the BVM on and
probe mode selected (see below), pin 7 is the one that reads +5 V against the
metal shell (the shell is normally chassis ground), and pin 4 is the one with
about 0 ohm to the shell (measured with the BVM off). Then number the rest from a datasheet of the exact plug you have.

## Serial settings

These are what `ca100.py` opens the port with (Minolta CA-100 factory
settings; the BVM's CA-100 mode follows the CA-100):

- 9600 baud, **7 data bits, even parity, 2 stop bits**
- no hardware or software flow control in the driver (CTS is only read)
- lines end with CR

The baud rate can be changed under Settings -> `probe_baud` if the BVM's probe
menu is set to something else.

## Before you plug in: tests

### 1. Adapter alone (loopback)

Put a wire between DB9 pins 2 and 3 of the adapter (and another between 7 and 8),
then in PowerShell:

```
pip install pyserial
python -m serial.tools.miniterm COM4 9600
```

(Use your COM port; Device Manager -> Ports shows it.) What you type should
come back on screen. If it does, the adapter works. Ctrl+] quits.

### 2. Check the cable with the meter (nothing plugged in)

Beep out each line: DB9 2 to DIN 6, DB9 3 to DIN 8, DB9 5 to DIN 4,
DB9 8 to DIN 3. Then check there is **no** connection between any two of them,
and nothing at all to DIN 7.

### 3. Check the BVM's levels (BVM on, cable in the BVM, adapter NOT connected)

Set the BVM to probe mode first (COLOR TEMP ADJ -> PROBE -> PROBE: CA-100),
because the port may stay idle otherwise. Measure DC volts on the loose DB9
female, black probe on pin 5 (GND):

| DB9 pin | Expected for RS-232 | What it means if different |
|---|---|---|
| 2 (BVM TXD) | **negative**, about -5 to -12 V (measured: -8 V) | about +3.3 or +5 V: the port is TTL level. **Stop**, do not connect the RS-232 adapter; tell Claude the reading. |
| 8 (BVM RTS) | positive when the BVM wants readings, negative otherwise | 0 V: RTS is not driven; the CTS wire does nothing (harmless) |
| 3 (BVM RXD) | near 0 V | - |

If pin 2 reads 0 V but pin 3 reads negative, TX and RX are the other way round
on your set: swap DB9 pins 2 and 3.

### 4. First run

1. Connect the adapter, start `python vtgcal.py` (pick "w" at startup if the VTG
   is not connected), menu "BVM probe mode", enter the adapter's COM port.
2. On the BVM: COLOR TEMP ADJ -> PROBE -> CA-100, set the target (or LOAD REF
   VALUE D65/D93), ColorMunki on the screen centre (white diffuser
   swung off the lens), a steady 100 IRE white picture on the input, START.
3. The screen prints every line the BVM sends (RX) and every reading sent (TX),
   and saves it all in `probe-log-*.txt`.
   - Nothing received: check the COM port, then try swapping DB9 pins 2 and 3.
   - Received garbage: the baud rate or format does not match; check the BVM's
     probe menu and Settings -> `probe_baud`.
   - Commands received but the BVM says probe error: send the log to Claude.

## Running the BVM's auto white balance (confirmed December 2026)

This completed with "PROCEDURE COMPLETE" on a BVM-D14H5J, with a ColorMunki Display as the probe.

1. Feed the BVM a synced signal on the selected input (it only needs sync; without it: SIGNAL UNSTABLE).
   Let the set warm up for 20 to 30 minutes and darken the room.
2. Meter on the centre of the screen, lens flat on the glass, diffuser swung away. Close HCFR and any
   other program that uses the meter.
3. BVM: MENU > COLOR TEMP ADJ > PROBE. PROBE = CA-100, X .313, Y .329, HIGH LIGHT 80, LOW LIGHT 0.1.
4. PC: `python bvm_probe.py COM3 --ccss <Argyll>\ref\CRT.ccss --log probe.txt`, then press START on the BVM.
5. The BVM shows a box in the middle and alternates between a dark and a white patch for one to six
   minutes. It saves by itself at the end; there is no confirm step.

What we learned the hard way:

- **Reply format** is exactly the Minolta manual's: `P1 313;329;80.0` CR (prefix, three digits). Without
  the prefix the BVM misreads the numbers and drives red (3 digits) or blue (4 digits) to REGISTER LIMIT.
- **Protocol:** 9600 7E2. The BVM sends CR, then `F1&M0&H0`, ends with `F0`. It gives up with CONNECT
  ERROR about 1.1 s after the last line, so a line must go out at least every 0.7 s (repeats of the last
  reading are fine). It drops CTS for a few seconds now and then; that is harmless.
- **LOW LIGHT must match the set.** The BVM's own low patch sits at about 0.1 cd/m2. With LOW LIGHT at
  2.7 (Sony's default), 2.4, 0.5 or even 0.2 the BVM pushes that patch brighter, runs out of range and
  stops with REGISTER LIMIT, usually after turning the patch green. 0.1 works.
- **Targets off D65 do not fit.** X .301 / Y .311 and X .307 / Y .320 both ended in REGISTER LIMIT.
- **The meter must be accurate in the dark.** spotread's fast mode (-Y A) and short frequency counts read
  dim patches green, and the BVM then chases a colour error that is not there. i1d3fast.CRTDev uses
  frame-locked counts on bright patches and period measurement on dim ones (checked against adaptive
  spotread at 2.1, 0.43 and 0.13 cd/m2). One reading takes about 1 s bright and 3 to 5 s dark.
- **Error messages:** CONNECT ERROR = no line in time. ANALYZER ERROR = readings it does not believe
  (zeros, noise). REGISTER LIMIT / ERROR AUTO WB = a gain or bias register ran out. Failed runs are not
  saved.
- **Internal patch versus external signal.** On this set a signal on the RGB input does not show the
  same colour as the BVM's internal test patch: after a successful run (internal white x .313 y .329 at
  80) the Extron's 100 % white read x .326 y .347 at 85 (same for a window pattern, same with R and B
  swapped), and its 5 % field read x .301 y .305. So the auto white balance alone does not give a D65
  grey scale for external sources here. A meter-guided manual adjustment on external fields (GAIN on
  100 % white, BIAS on 20 %) brought the external white to x .3145 y .332. Why the two differ is open.

## Unknowns

- Why the internal patches and an external RGB signal differ (see above).
- Whether the BVM can be started from the PC. Not over this cable: the probe only answers. It would need
  the RS-485 SERIAL REMOTE port and Sony's remote protocol.
- The other PROBE settings (one sends `IDR`, one sends `S`, one talks at 4800 baud) are not emulated.

## Sources

- Sony BVM-D9/D14 Operation Manual (connector list, OPTION = Mini-DIN 8,
  probe cable tables): consolemods.org, `Sony_BVM-D14_BVM-D9_Operation_Manual.pdf`
- Sony BVM-D9H1J manual on manualslib, page 120 (Mini-DIN 8 and D-sub 25 pin tables)
- Sony BVM-D20F1U manual (manualsdir, page 75) and BVM-14F5U manual (manualslib,
  page 33): same CA-100 cable tables
- Sony BVM-D14H maintenance manual (archive.org): OPTION is "Remote control,
  Mini-DIN 8-pin"; SERIAL REMOTE is RS-485
- ConsoleMods BKM-11R page: BKM-11R plugs into the OPTION port
- Konica Minolta CA-100Plus manual: 9600 baud, 7E2 (as used in `ca100.py`)
