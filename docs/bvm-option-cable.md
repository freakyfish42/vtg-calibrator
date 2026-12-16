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
| 2 (BVM TXD) | **negative**, about -5 to -12 V | about +3.3 or +5 V: the port is TTL level. **Stop**, do not connect the RS-232 adapter; tell Claude the reading. |
| 8 (BVM RTS) | positive when the BVM wants readings, negative otherwise | 0 V: RTS is not driven; the CTS wire does nothing (harmless) |
| 3 (BVM RXD) | near 0 V | - |

If pin 2 reads 0 V but pin 3 reads negative, TX and RX are the other way round
on your set: swap DB9 pins 2 and 3.

### 4. First run

1. Connect the adapter, start `python vtgcal.py` (pick "w" at startup if the VTG
   is not connected), menu "BVM probe mode", enter the adapter's COM port.
2. On the BVM: COLOR TEMP ADJ -> PROBE -> CA-100, set the target (or LOAD REF
   VALUE D65/D93), ColorMunki on the screen centre, START.
3. The screen prints every line the BVM sends (RX) and every reading sent (TX),
   and saves it all in `probe-log-*.txt`.
   - Nothing received: check the COM port, then try swapping DB9 pins 2 and 3.
   - Received garbage: the baud rate or format does not match; check the BVM's
     probe menu and Settings -> `probe_baud`.
   - Commands received but the BVM says probe error: send the log to Claude.

## Unknowns

These could not be confirmed from the public documents and are worth checking
on the set:

1. **Voltage levels.** No Sony document found states the OPTION port's levels.
   RS-232 is inferred from Sony using a passive cable to the CA-100. Test 3
   above settles it before anything is connected.
2. **Which side the signal names describe.** The Mini-DIN table names TXD 6 /
   RXD 8 / RTS 3. This guide reads them as the BVM's own signals (matching how
   the real cable must cross over to the CA-100). If test 3 shows the negative
   idle voltage on pin 3 instead of pin 2, swap them.
3. **The BKM-11R also uses this port** (reported as RS-422, 5 V powered). Pins
   1, 2 and 5 may carry those signals. They are left unconnected here, so the
   cable is safe, but do not plug this cable in while the BVM is set up for a
   BKM-11R.
4. **The BVM's exact CA-100 protocol** (what it sends, whether it wants the
   "P1 " prefix) comes from the CA-100's manual, not from Sony. The log from
   the first run is what shows it; `probe_prefix` can be switched off in Settings.
5. **J (Japanese) model menus** may label the probe options differently from the
   English manual.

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
