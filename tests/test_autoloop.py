"""Automatic white balance loop: simulated BVM + ColorMunki, dry-run and serial links."""
import os
import random
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import servicelink  # noqa: E402
import vtgcal as V  # noqa: E402


@pytest.fixture(autouse=True)
def no_disk(monkeypatch):
    monkeypatch.setattr(V, "save_config", lambda prof: None)
    random.seed(1234)


def quiet(*a, **k):
    pass


def sim_setup(**overrides):
    tv = V.FakeTV()
    vtg, meter = V.FakeVTG(tv), V._FastFakeMeter(tv)
    cfg = dict(V.PROFILE_DEFAULTS, **V.TEMPLATES[2][1])
    cfg.update(name="sim", _slug="_sim", values={k: 0 for k in V.ALL_KEYS}, settle=0, _demo_tv=tv)
    cfg.update(overrides)
    V.set_white_point(cfg)
    return tv, vtg, meter, cfg


def test_simulated_loop_converges_in_dry_run():
    res = V.simulate(echo=quiet, seed=7)
    assert res["status"] in ("ok", "one_step")
    assert res["rounds"] <= 10
    assert max(abs(x) for x in res["errors"][-1]) < 2.0
    assert res["verify"]["de_avg"] < 1.0
    assert res["sent"], "the loop should have sent commands"
    x, y = res["verify"]["white_xy"]
    assert abs(x - 0.3127) < 0.003 and abs(y - 0.3290) < 0.003


@pytest.mark.parametrize("seed", range(5))
def test_converges_for_several_noise_seeds(seed):
    assert V.simulate(echo=quiet, seed=seed)["status"] in ("ok", "one_step")


def test_dry_run_without_simulator_stops_after_one_round():
    tv, vtg, meter, cfg = sim_setup()
    link = servicelink.DryRunLink("{code}={value}\\r", V.parse_codes(cfg), sim_tv=None, echo=quiet)
    before = dict(cfg["values"])
    res = V.auto_balance(vtg, meter, cfg, link, echo=quiet)
    assert res["status"] == "dry_run" and res["rounds"] == 1
    assert cfg["values"] == before                         # nothing applied
    assert all(v == 0 for v in tv.knobs.values())          # the "set" was not touched
    assert res["sent"]


def test_max_change_guard_stops_before_going_far():
    tv, vtg, meter, cfg = sim_setup(max_change=2)
    link = servicelink.DryRunLink(sim_tv=tv, echo=quiet)
    res = V.auto_balance(vtg, meter, cfg, link, echo=quiet)
    assert res["status"] == "max_change"
    assert all(abs(cfg["values"][k] - cfg["original_values"][k]) <= 2 for k in V.adjust_keys(cfg))


def test_wrong_sign_commands_are_caught():
    """If the real port did the opposite of what we send, the loop must stop, not run away."""
    tv, vtg, meter, cfg = sim_setup(max_change=20)

    class Backwards(servicelink.DryRunLink):
        def send_values(self, changes):
            for k, (old, new) in changes.items():
                self.sent.append((k, old, new, ""))
                tv.knobs[k] -= new - old

    res = V.auto_balance(vtg, meter, cfg, Backwards(sim_tv=tv, echo=quiet), max_rounds=12, echo=quiet)
    assert res["status"] in ("diverging", "max_change")


def test_limits_respected():
    tv, vtg, meter, cfg = sim_setup(limits="rc:0-1,bc:0-1,rd:0-1,bd:0-1")
    res = V.auto_balance(vtg, meter, cfg, servicelink.DryRunLink(sim_tv=tv, echo=quiet), echo=quiet)
    assert res["status"] in ("limits", "one_step", "stalled")
    assert all(0 <= cfg["values"][k] <= 1 for k in V.adjust_keys(cfg))


def test_unknown_values_refused():
    tv, vtg, meter, cfg = sim_setup(values={})
    with pytest.raises(RuntimeError):
        V.auto_balance(vtg, meter, cfg, servicelink.DryRunLink(echo=quiet), echo=quiet)


def test_parse_codes():
    assert V.parse_codes({"service_codes": "rd:RGAIN, bd=BGAIN;rc:RBIAS"}) == \
        {"rd": "RGAIN", "bd": "BGAIN", "rc": "RBIAS"}


def test_format_command():
    f = servicelink.format_command
    assert f("{code}={value}\\r", "rd", 3, 7, {"rd": "RG"}) == "RG=7\r"
    assert f("\\x02{key} {hex2}\\x03", "bd", 0, 255) == "\x02bd FF\x03"
    assert f("{key}{delta}", "rc", 5, 2) == "rc-3"


class FakeSerial:
    def __init__(self):
        self.out = b""

    def write(self, b):
        self.out += b

    def read(self, n):
        return b"OK\r"

    def close(self):
        pass


def test_serial_link_writes_template():
    ser = FakeSerial()
    link = servicelink.SerialLink("COMX", "{code} {value}\\r\\n", {"rd": "RGAIN"}, gap=0, echo=quiet, ser=ser)
    link.send_values({"rd": (0, 5), "bd": (2, 1)})
    assert ser.out == b"RGAIN 5\r\nbd 1\r\n"
    assert [s[:3] for s in link.sent] == [("rd", 0, 5), ("bd", 2, 1)]


def test_serial_link_needs_template():
    with pytest.raises(servicelink.LinkError):
        servicelink.SerialLink("COMX", "", ser=FakeSerial(), echo=quiet)


def test_serial_link_log_file(tmp_path):
    p = tmp_path / "log.txt"
    link = servicelink.SerialLink("COMX", "{key}={value}\\r", gap=0, echo=quiet, log_path=str(p), ser=FakeSerial())
    link.send_values({"rc": (0, 1)})
    link.close()
    text = p.read_text()
    assert "TX" in text and "rc=1" in text and "RX" in text
