import json
import math
import threading
import urllib.error
import urllib.request

import numpy as np
import pytest

from loopwright import ModelError, Process, Session, library, tuning
from loopwright.blocks import compile_expression
from loopwright.mpc import MPC
from loopwright.pid import PID
from loopwright.server import serve
from loopwright.strategies import STRATEGIES


def simple(blocks, source, dt=0.01, **kw):
    return dict(name="t", dt=dt, trend=60, blocks=blocks, pvs=[dict(name="PV", source=source)], **kw)


LAG = simple([dict(id="p", type="lag", inputs={"in": "MV1"}, params=dict(gain=1.0, tau=5.0))], "p")


def quiet(model, strategy=None):
    s = Session(model, strategy)
    for p in s.proc.pvs:
        p["noise"] = 0
    return s


def close(s):
    """Put every loop in its normal mode, inner loops first."""
    for i in reversed(range(len(s.strategy.loops))):
        s.set_mode(i, "CAS" if s.strategy.loops[i].has_cas else "AUTO")


# ---------------------------------------------------------------- process
def test_lag_matches_analytic_solution():
    p = Process(LAG)
    p.mv[0] = 60
    for _ in range(500):
        p.step()
    assert p.read()[0] == pytest.approx(50 + 10 * (1 - math.exp(-1)), abs=0.02)


@pytest.mark.parametrize("theta", [0.5, 2.0, 7.3])
def test_deadtime_delays_by_theta(theta):
    p = Process(simple([dict(id="d", type="deadtime", inputs={"in": "MV1"}, params=dict(theta=theta))], "d"))
    p.mv[0], n = 60, 0
    while p.read()[0] < 55:
        p.step()
        n += 1
    assert n * p.dt == pytest.approx(theta, abs=0.021)


def test_all_library_models_start_steady():
    for key, m in library.MODELS.items():
        if m.get("start_auto"):
            continue
        p = Process(m)
        a = p.read(False)
        for _ in range(int(m["trend"] / 4 / p.dt)):
            p.step()
        assert p.read(False) == pytest.approx(a, abs=0.05), key


@pytest.mark.parametrize("bad", [
    {}, {"blocks": []}, simple([dict(id="a", type="nope")], "a"), simple([dict(id="a", type="gain", inputs={"in": "zz"})], "a"),
    simple([dict(id="a", type="gain", inputs={"in": "b"}), dict(id="b", type="gain", inputs={"in": "a"})], "a"),
    simple([dict(id="a", type="gain", params={"gain": "x"})], "a"), {**LAG, "dt": 0}, {**LAG, "pvs": []}])
def test_bad_models_are_refused(bad):
    with pytest.raises(ModelError):
        Process(bad)


def test_expression_is_safe():
    assert compile_expression("2*a^2 + max(b, 1) if a > 0 else 0", "ab")([3.0, 0.0]) == 19
    for text in ("__import__('os')", "a.real", "(lambda: 1)()", "[1][0]", "open('x')", "'a'", "a if", "c"):
        with pytest.raises(ValueError):
            compile_expression(text, "ab")


def test_stiction_holds_the_valve():
    p = Process(simple([dict(id="v", type="valve", inputs={"in": "MV1"}, params=dict(stiction=3.0))], "v"))
    p.mv[0] = 52
    for _ in range(200): p.step()
    assert p.read()[0] == pytest.approx(50)
    p.mv[0] = 54
    for _ in range(200): p.step()
    assert p.read()[0] == pytest.approx(54, abs=0.01)


# ------------------------------------------------------------- controller
def test_pi_closed_loop_matches_theory():
    # Ti = tau cancels the pole, leaving a first-order loop with time constant tau/K.
    s = Session(LAG, "feedback")
    s.tune(0, K=2.0, Ti=5.0)
    s.set_mode(0, "AUTO")
    s.set_sp(0, 60)
    s.run(2.5)
    assert s.proc.read()[0] == pytest.approx(50 + 10 * (1 - math.exp(-1)), abs=0.1)


def test_p_only_offset():
    s = Session(LAG, "feedback")
    s.tune(0, K=4.0, Ti=0)
    s.set_mode(0, "AUTO")
    s.set_sp(0, 60)
    s.run(60)
    assert 60 - s.proc.read()[0] == pytest.approx(10 / 5, abs=0.02)


@pytest.mark.parametrize("cfg", [{}, dict(beta=0.0), dict(form="series", Td=1.0), dict(form="parallel", K=2.0), dict(error="gap"),
                                 dict(error="squared"), dict(reverse_out=False, Ti=0)])
def test_man_auto_and_retuning_are_bumpless(cfg):
    s = quiet("practice")
    s.tune(0, **cfg)
    s.set_out(0, 47)
    s.run(100)
    s.set_mode(0, "AUTO")
    s.run(0.1)
    assert s.loop(0).out == pytest.approx(47, abs=0.2)
    if s.loop(0).c["Ti"]:
        s.tune(0, K=4.0, Ti=20.0)
        s.run(0.1)
        assert s.loop(0).out == pytest.approx(47, abs=0.2)


def test_antiwindup_recovers_sooner():
    over = {}
    for how in ("none", "clamp", "back-calculation"):
        s = Session(LAG, "feedback")
        s.tune(0, K=2.0, Ti=2.0, antiwindup=how, out_high=70)
        s.set_mode(0, "AUTO")
        s.set_sp(0, 90)
        s.run(30)
        s.set_sp(0, 55)
        s.run(3)
        over[how] = s.metrics[0].iae
    assert over["none"] > 1.3 * over["back-calculation"] and over["none"] > 1.3 * over["clamp"]


def test_output_limits_rate_and_sp_ramp():
    s = Session(LAG, "feedback")
    s.tune(0, K=50.0, out_low=20, out_high=80, out_rate=10, sp_rate=5)
    s.set_mode(0, "AUTO")
    s.set_sp(0, 100)
    s.run(1)
    assert s.loop(0).sp_work == pytest.approx(55, abs=0.1) and s.loop(0).out <= 60.2
    s.run(20)
    assert s.loop(0).out == 80


def test_reverse_output_with_fail_open_valve():
    m = simple([dict(id="v", type="valve", inputs={"in": "MV1"}, params=dict(fail="open"))], "v")
    s = Session(m, "feedback")
    s.tune(0, K=0.3, Ti=0.3, reverse_out=True)
    s.set_mode(0, "AUTO")
    s.set_sp(0, 70)
    s.run(10)
    assert s.proc.read()[0] == pytest.approx(70, abs=0.1) and s.proc.mv[0] == pytest.approx(30, abs=0.1)


def test_bad_settings_are_refused_and_leave_state_alone():
    c = PID()
    for bad in (dict(K=-1), dict(K="abc"), dict(Ti=float("nan")), dict(form="x"), dict(zzz=1), dict(out_low=90, out_high=10),
                dict(zones=[]), dict(zones=[[1, 2]]), dict(zones=3), dict(deriv_filter=0)):
        before = json.dumps(c.c)
        with pytest.raises(ValueError):
            c.configure(bad)
        assert json.dumps(c.c) == before


# ------------------------------------------------------------- strategies
SETUPS = [(k, st) for k, m in library.MODELS.items() for st in dict.fromkeys([*m["setups"], *m.get("params", {})])]


@pytest.mark.parametrize("model,strategy", SETUPS)
def test_every_setup_controls_its_process(model, strategy):
    s = quiet(model, strategy)
    trend = s.proc.trend
    if strategy == "mpc":
        s.identify()
    close(s)
    a, b, _ = s._span(0)
    if not s.loop(0).has_cas:
        s.set_sp(0, a + (s.loop(0).sp - 5) * (b - a) / 100)
    s.run(2 * trend)
    s.set_load(0, s.loads[0].base + 5)
    s.run(3 * trend)
    n = s.strategy.p["cvs"] if strategy == "mpc" else 1 if strategy == "override" else len(s.strategy.loops)
    for c in s.strategy.loops[:n]:
        # The big valve in "vent" sticks on purpose, so its position loop hunts a little.
        assert abs(c.sp_work - c.pv) < (2.0 if strategy == "midrange" else 0.5), c.name


def test_every_strategy_runs_on_every_model_it_accepts():
    for key in library.MODELS:
        for name, st in STRATEGIES.items():
            if len(library.MODELS[key]["pvs"]) >= st.needs_pv:
                s = Session(key, name)
                s.run(s.proc.dt * 200)
                json.dumps(s.live()), json.dumps(s.state())


def peak(model, strategy, load, size, **params):
    s = quiet(model, strategy)
    for k, v in params.items():
        s.set_param(k, v)
    close(s)
    s.run(1)
    s.set_load(load, s.loads[load].base + size)
    s.run(s.proc.trend)
    return s.metrics[0].peak


def test_cascade_and_feedforward_pay_off():
    assert peak("heater", "cascade", 1, -20) < 0.3 * peak("heater", "feedback", 1, -20)
    assert peak("heater", "ff-multiply", 0, 10) < 0.4 * peak("heater", "ff-multiply", 0, 10, ff_on=False)
    assert peak("drum", "cascade-ff", 0, 10) < 0.8 * peak("drum", "feedback", 0, 10)


def test_cascade_closes_bumplessly():
    s = quiet("heater", "cascade")
    s.set_mode(1, "AUTO"); s.set_sp(1, 500); s.run(60)
    before = s.loop(1).out
    s.set_mode(0, "AUTO"); s.set_mode(1, "CAS"); s.run(0.2)
    assert s.loop(1).out == pytest.approx(before, abs=0.5)


def test_ratio_follows_wild_flow():
    s = quiet("blend", "ratio")
    s.set_mode(0, "CAS"); s.set_load(0, 70); s.run(10)
    wild, add = s.proc.eng(1, s.pv[1]), s.proc.eng(0, s.pv[0])
    assert add == pytest.approx(0.05 * wild, rel=0.01)


def test_override_takes_over_and_returns():
    s = quiet("pump", "override")
    close(s)
    s.set_load(0, 20); s.run(15)
    assert s.strategy.active == 1 and s.pv[1] == pytest.approx(35, abs=0.5)
    s.set_load(0, 50); s.run(5)
    assert s.strategy.active == 0 and s.pv[0] == pytest.approx(50, abs=0.5)


def test_decoupling_reduces_interaction():
    def upset(strategy):
        s = quiet("column", strategy)
        s.tune(0, K=1.6, Ti=13.0); s.tune(1, K=1.1, Ti=13.0, action="direct")
        close(s); s.set_sp(0, s.proc.eng(0, s.loop(0).sp + 5)); s.run(120)
        return s.metrics[1].iae
    assert upset("decouple") < 0.6 * upset("dual") and upset("decouple-inv") < 0.6 * upset("dual")


def test_smith_beats_pi_on_dead_time():
    def iae(st):
        s = quiet("dryer", st)
        s.set_mode(0, "AUTO"); s.set_sp(0, 60); s.run(80)
        return s.metrics[0].iae
    assert iae("smith") < 0.8 * iae("feedback")


def test_split_range_uses_both_valves():
    s = quiet("jacket", "split-range")
    s.set_mode(0, "AUTO"); s.set_load(0, 80); s.run(120)
    assert s.proc.mv[0] > 5 and s.proc.mv[1] == 0
    s.set_load(0, 10); s.run(120)
    assert s.proc.mv[0] == 0 and s.proc.mv[1] > 5


def test_unstable_reactor_needs_control():
    s = quiet("reactor"); s.set_load(0, 55); s.run(20)
    assert abs(s.pv[0] - 50) < 0.5
    s.set_mode(0, "MAN"); s.set_load(0, 60); s.run(20)
    assert abs(s.pv[0] - 50) > 5


# -------------------------------------------------------------------- MPC
def test_mpc_respects_limits_and_optimality():
    i = np.arange(41)
    S = np.zeros((2, 4, 41))
    S[0, 0], S[0, 1], S[1, 0], S[1, 1] = (g * (1 - np.exp(-i / 5)) for g in (1.2, -0.8, 0.7, -1.3))
    m = MPC(S, 40, 5, 0.05, 0.0)
    m.start([50, 50])
    x = m.solve([55, 50], [50, 50], [0, 0], [100, 100])
    big = m.solve([55, 50], [50, 50], [-1e6] * 2, [1e6] * 2)
    assert x == pytest.approx(big)
    lim = m.solve([90, 50], [50, 50], [0, 0], [53, 100])
    assert 50 + lim[0] <= 53 + 1e-9
    assert m.solve([55, 50], [50, 50], [0, 0], [100, 100], (True, False))[1] == 0


def test_mpc_measured_load_helps():
    def iae(ff):
        s = quiet("column", "mpc"); s.identify(); s.set_param("load_ff", ff); s.set_mode(0, "AUTO"); s.run(5)
        s.set_load(0, 65); s.run(100)
        return s.metrics[0].iae + s.metrics[1].iae
    assert iae(True) < 0.5 * iae(False)


def test_mpc_integrating_process():
    s = quiet("level", "mpc")
    s.identify(); s.set_mode(0, "AUTO"); s.set_sp(0, 60); s.run(200)
    assert s.pv[0] == pytest.approx(60, abs=0.5)
    s.set_load(0, 60); s.run(200)
    assert s.pv[0] == pytest.approx(60, abs=0.5)


# ----------------------------------------------------------------- tuning
@pytest.mark.parametrize("kind,true", [("fopdt", dict(K=1.7, tau=6.0, theta=2.0)), ("sopdt", dict(K=-0.9, tau=8.0, tau2=3.0, theta=1.0)),
                                       ("integrating", dict(K=0.1, theta=1.5))])
def test_fit_recovers_parameters(kind, true):
    g, th = true["K"], dict(id="d", type="deadtime", inputs={"in": "MV1"}, params=dict(theta=true["theta"]))
    if kind == "integrating":
        bl = [th, dict(id="s", type="gain", inputs={"in": "d"}, params=dict(bias=-50)), dict(id="p", type="integrator", inputs={"in": "s"}, params=dict(gain=g))]
    else:
        bl = [th, dict(id="p", type="lag", inputs={"in": "d"}, params=dict(gain=g, tau=true["tau"]))]
        if kind == "sopdt":
            bl.append(dict(id="q", type="lag", inputs={"in": "p"}, params=dict(tau=true["tau2"])))
    m = simple(bl, bl[-1]["id"], dt=0.02)
    if g < 0:
        m["pvs"][0].update(low=-100, high=0)
    s = Session(m, "feedback")
    s.run(5); s.set_out(0, 55); s.run(50 if kind != "integrating" else 15)
    f = s.fit(0, 60, kind)
    assert f["r2"] > 0.999
    for k, v in true.items():
        assert f[k] == pytest.approx(v, rel=0.06), k


def test_fit_needs_excitation():
    s = quiet("practice"); s.run(60)
    with pytest.raises(ValueError, match="did not move"):
        s.fit()


def test_relay_finds_ultimate_point():
    s = quiet("practice"); s.run(1); s.start_relay(0, 5); s.run(200)
    r = s.result
    # Exact values for 1.5 e^-s / ((8s+1)(2s+1)(0.2s+1))
    w = np.linspace(0.05, 3, 200000)
    G = 1.5 * np.exp(-1j * w) / ((8j * w + 1) * (2j * w + 1) * (0.2j * w + 1))
    i = np.argmax(np.unwrap(np.angle(G)) < -math.pi)
    assert r["Pu"] == pytest.approx(2 * math.pi / w[i], rel=0.15) and r["Ku"] == pytest.approx(1 / abs(G[i]), rel=0.2)
    assert s.loop(0).mode == "MAN" and s.relay is None


def test_margins_against_analytic_case():
    # P control of an integrator with delay: Lw = Kc K e^{-sL}/s.
    f = tuning.frequency(dict(kind="integrating", K=0.5, theta=1.0), 1.0, 0, 0)
    assert f["gm"] == pytest.approx(math.pi, rel=0.01) and f["pm"] == pytest.approx(90 - math.degrees(0.5), abs=0.5)
    assert not tuning.frequency(dict(kind="fopdt", K=1, tau=5.0, theta=2.0), 50.0, 5.0, 0)["stable"]


def test_rules_give_stable_loops():
    for m in (dict(kind="fopdt", K=1.5, tau=9.0, theta=2.0), dict(kind="fopdt", K=1.0, tau=3.0, theta=6.0),
              dict(kind="sopdt", K=1.0, tau=9.0, tau2=3.0, theta=1.0), dict(kind="integrating", K=0.1, theta=1.0)):
        for r in tuning.rules(m):
            if m["theta"] < m.get("tau", 9) or "Ziegler" not in r["rule"] and "Cohen" not in r["rule"]:
                assert tuning.frequency(m, r["K"], r["Ti"], r["Td"])["stable"], (m, r)


def test_optimiser_improves_and_leaves_session_alone():
    s = quiet("practice"); s.tune(0, K=0.3, Ti=30.0, Td=0.0)
    before = json.dumps(s.save())
    r = s.optimise(0, "balanced")
    assert r["score"] < 0.6 * r["before"] and json.dumps(s.save()) == before


# ------------------------------------------------------- files and server
def test_save_restore_round_trip():
    for key, st in (("ph", "feedback"), ("heater", "cascade"), ("column", "mpc")):
        s = quiet(key, st)
        if st == "mpc": s.identify()
        close(s); s.run(10)
        d = json.loads(json.dumps(s.save()))
        t = Session(); t.restore(d)
        assert [c.mode for c in t.strategy.loops] == [c.mode for c in s.strategy.loops] and t.strategy.p == s.strategy.p
        t.run(1)


def test_bad_files_leave_session_alone():
    s = Session(); d = s.save(); before = json.dumps(d)
    for bad in (None, [], {}, {**d, "strategy": "x"}, {**d, "loops": [{"config": {"K": "x"}}]}, {**d, "model": {}}, {**d, "loads": [5]}):
        with pytest.raises(ValueError):
            s.restore(bad)
    assert json.dumps(s.save()) == before


def test_loads_stay_within_limits():
    s = Session(); s.set_load(0, on=True, walk=True, walk_size=20, step=True, sine=True, low=30, high=70); s.run(200)
    x = s.history()["load1"]
    assert x[1:].min() >= 30 and x.max() <= 70 and x.std() > 2


@pytest.fixture
def web():
    srv = serve(Session(), 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def call(path, body=None, **head):
        data = None if body is None else json.dumps(body).encode()
        r = urllib.request.Request(base + path, data, {"Content-Type": "application/json", **head} if data else head)
        try:
            with urllib.request.urlopen(r) as f:
                return f.status, f.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
    yield call
    srv.shutdown(); srv.server_close()


def test_server(web):
    for p in ("/", "/app.js", "/trend.js", "/builder.js", "/lessons.js", "/style.css", "/api/catalogue", "/api/state", "/api/live", "/api/save", "/api/csv", "/api/inspect"):
        assert web(p)[0] == 200, p
    assert web("/api/command", {"cmd": "set_out", "args": {"loop": 0, "value": 60}})[0] == 200
    for bad in ({"cmd": "step"}, {"cmd": "__init__"}, {"cmd": "set_out", "args": {"loop": 9, "value": 1}}, {"cmd": "set_out", "args": {"loop": 0, "value": "x"}}, []):
        assert web("/api/command", bad)[0] == 400
    assert web("/../session.py")[0] == 404
    assert web("/api/state", Origin="http://evil.example")[0] == 403 and web("/api/state", Host="evil.example")[0] == 403
