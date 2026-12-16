"""Send white-balance values (gain / bias) to a monitor's service or remote port.

The BVM-D14H5's own command set for COLOR TEMP gain/bias is not known yet, so nothing
here hard-codes it. A link takes a set of changes {control: (old, new)} and either
  * DryRunLink   - only logs what it would send (and, in the simulator, turns the
                   simulated set's knobs so the loop can be tested end to end), or
  * SerialLink   - formats each change with a template from the profile and writes it
                   to a serial port, logging every byte both ways.

Template fields: {code} (per-control code from the profile, defaults to the key),
{key} (rc gc bc rd gd bd), {value} (new absolute value), {delta} (signed change),
{old}, and {hex2} (new value as two hex digits). Escapes \\r \\n \\x02 \\x03 are understood,
e.g. "{code}={value}\\r" or "\\x02SET {code} {hex2}\\x03".
"""
import codecs
import time
from datetime import datetime


def unescape(text):
    return codecs.decode(text, "unicode_escape") if text else ""


def format_command(template, key, old, new, codes=None):
    code = (codes or {}).get(key) or key
    return unescape(template).format(code=code, key=key, value=new, delta=f"{new - old:+d}", old=old,
                                     hex2=f"{new & 0xFF:02X}")


class LinkError(Exception):
    pass


class _Logged:
    def __init__(self, echo=print, log_path=None):
        self.echo = echo
        self.log = open(log_path, "a", encoding="utf-8") if log_path else None
        self.sent = []          # (key, old, new, raw text) in order

    def _log(self, kind, text):
        line = f"{datetime.now():%H:%M:%S.%f}"[:-3] + f"  {kind:3s} {text}"
        if self.log:
            self.log.write(line + "\n")
            self.log.flush()
        self.echo("  " + line)

    def close(self):
        if self.log:
            self.log.close()
            self.log = None


class DryRunLink(_Logged):
    """Never touches a port. With sim_tv (vtgcal.FakeTV) the simulated set follows the commands."""
    name = "dry run"

    def __init__(self, template="{code}={value}\\r", codes=None, sim_tv=None, echo=print, log_path=None):
        super().__init__(echo, log_path)
        self.template, self.codes, self.sim_tv = template or "{code}={value}\\r", codes or {}, sim_tv

    @property
    def moves_display(self):
        """True when sending actually changes what the meter will read next."""
        return self.sim_tv is not None

    def send_values(self, changes):
        for key, (old, new) in changes.items():
            raw = format_command(self.template, key, old, new, self.codes)
            self.sent.append((key, old, new, raw))
            self._log("DRY", f"would send {raw!r}")
            if self.sim_tv is not None:
                self.sim_tv.knobs[key] += new - old


class SerialLink(_Logged):
    """Writes each change to a serial port using the profile's template. Experimental."""
    name = "serial"
    moves_display = True

    def __init__(self, port, template, codes=None, baud=9600, fmt="8N1", reply=True, gap=0.1,
                 echo=print, log_path=None, ser=None):
        if not template:
            raise LinkError("No service_cmd template in this profile - the BVM's command format is not "
                            "known yet. Use dry run, or set Settings -> service_cmd.")
        super().__init__(echo, log_path)
        self.template, self.codes, self.reply, self.gap = template, codes or {}, reply, gap
        if ser is not None:
            self.ser = ser
        else:
            import serial
            fmt = (fmt or "8N1").upper()
            self.ser = serial.Serial(port, int(baud), bytesize=int(fmt[0]),
                                     parity={"N": serial.PARITY_NONE, "E": serial.PARITY_EVEN,
                                             "O": serial.PARITY_ODD}[fmt[1]],
                                     stopbits=int(fmt[2]), timeout=0.5)

    def send_values(self, changes):
        for key, (old, new) in changes.items():
            raw = format_command(self.template, key, old, new, self.codes)
            try:
                self.ser.write(raw.encode("latin-1"))
            except Exception as e:
                raise LinkError(f"serial write failed: {e}")
            self.sent.append((key, old, new, raw))
            self._log("TX", repr(raw))
            if self.reply:
                ans = self.ser.read(64)
                self._log("RX", repr(ans) if ans else "(nothing)")
            time.sleep(self.gap)

    def close(self):
        try:
            self.ser.close()
        except Exception:
            pass
        super().close()
