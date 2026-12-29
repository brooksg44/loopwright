"""Built-in process models and ready-tuned setups (all original to Loopwright)."""
from __future__ import annotations


def B(id, type, inputs=None, **params):
    if isinstance(inputs, str):
        inputs = {"in": inputs}
    return {"id": id, "type": type, "inputs": inputs or {}, "params": params}


def V(id, mv, **params):
    return B(id, "valve", mv, **params)


def E(id, formula, *src):
    return B(id, "expression", dict(zip("abcdef", src)), formula=formula)


def PV(name, source, units="%", low=0, high=100, percent=False, noise=0.0):
    return dict(name=name, source=source, units=units, low=low, high=high, percent=percent, noise=noise)


def T(label, block, param):
    return dict(label=label, block=block, param=param)


def L(K, Ti, Td=0.0, action="reverse", **kw):
    return dict(K=K, Ti=Ti, Td=Td, action=action, **kw)


MODELS: dict[str, dict] = {}


def model(key, name, description, blocks, pvs, setups, dt=0.02, trend=60, mv0=(50, 50), load0=(50, 50), **kw):
    MODELS[key] = dict(name=name, description=description, dt=dt, trend=trend, mv0=list(mv0), load0=list(load0),
                       blocks=blocks, pvs=pvs, setups=setups, **kw)


model("practice", "Practice process", "A general-purpose self-regulating process: two lags, one minute of dead time, and a "
      "load that pushes the PV down. Start here.",
      [V("valve", "MV1", tau=0.2), B("major", "lag", "valve", gain=1.5, tau=8), B("minor", "lag", "major", tau=2),
       B("delay", "deadtime", "minor", theta=1), B("load_lag", "lag", "LOAD1", gain=-0.8, tau=4),
       B("pv", "sum", {"a": "delay", "b": "load_lag"}, bias=30)],
      [PV("Temperature", "pv", "°C", 100, 300, True)],
      {"feedback": [L(1.8, 9, 1.2)], "smith": [L(3.5, 9)], "ff-add": [L(1.8, 9, 1.2)]}, mv0=(40, 50),
      params={"smith": dict(Km=1.5, tau=9.2, theta=2.0), "imc": dict(Km=1.5, tau=9.2, theta=2.0, lam=3),
              "dahlin": dict(Km=1.5, tau=9.2, theta=2.0, lam=3), "ff-add": dict(gain=0.533, lead=10, lag=5)},
      tunables=[T("Process gain", "major", "gain"), T("Major lag, min", "major", "tau"), T("Minor lag, min", "minor", "tau"),
                T("Dead time, min", "delay", "theta"), T("Load gain", "load_lag", "gain"),
                T("Valve stiction, %", "valve", "stiction"), T("Valve backlash, %", "valve", "backlash")])

model("flow", "Water flow loop", "A fast, noisy flow loop through an equal-percentage valve. Its gain changes with valve "
      "opening. LOAD1 is upstream pressure. Try the stiction setting.",
      [V("valve", "MV1", tau=0.05, characteristic="equal-percent", rangeability=30, max_flow=300),
       E("flow", "a*sqrt(b/50)", "valve", "LOAD1"), B("meter", "lag", "flow", tau=0.03)],
      [PV("Flow", "meter", "m³/h", 0, 300, noise=0.4)], {"feedback": [L(0.4, 0.1, pv_filter=0.02)]},
      dt=0.005, trend=6, mv0=(75, 50),
      tunables=[T("Valve stiction, %", "valve", "stiction"), T("Valve backlash, %", "valve", "backlash"),
                T("Valve lag, min", "valve", "tau"), T("Characteristic", "valve", "characteristic"),
                T("Fail position", "valve", "fail"), T("Valve stuck (0/1)", "valve", "stuck")])

model("level", "Surge tank level", "An integrating process: the level only holds still when inflow (LOAD1) equals outflow "
      "(the valve). Tight or averaging control are both reasonable goals.",
      [V("outlet", "MV1", tau=0.1), B("inflow", "lag", "LOAD1", tau=0.2),
       B("net", "sum", {"a": "inflow", "b": "outlet"}, kb=-1), B("tank", "integrator", "net", gain=0.08, low=0, high=100),
       B("overflow", "compare", {"a": "tank"}, operator=">", threshold=95, deadband=2),
       B("empty", "compare", {"a": "tank"}, operator="<", threshold=5, deadband=2)],
      [PV("Level", "tank", "%", 0, 100, noise=0.1)], {"feedback": [L(4, 12, action="direct")]}, trend=60,
      dos=[dict(name="High level", source="overflow"), dict(name="Low level", source="empty")],
      tunables=[T("Integrating rate, 1/min", "tank", "gain"), T("Outlet valve stiction, %", "outlet", "stiction")])

model("heater", "Fired heater", "Fuel (PV2) heats a process stream (PV1, outlet temperature). LOAD1 is feed rate, LOAD2 is "
      "fuel header pressure. The natural home of cascade and feedforward.",
      [V("fuel_valve", "MV1", tau=0.08), E("fuel", "a*sqrt((20+1.6*b)/100)", "fuel_valve", "LOAD2"),
       B("fuel_meter", "lag", "fuel", tau=0.05), B("feed", "lag", "LOAD1", tau=1.0),
       E("rise", "60*a/max(10,b)", "fuel_meter", "feed"), B("tubes", "lag", "rise", tau=6), B("wall", "lag", "tubes", tau=1.5),
       B("transfer", "deadtime", "wall", theta=0.8), B("feed_meter", "lag", "LOAD1", tau=0.05)],
      [PV("Outlet temp", "transfer", "°C", 200, 400, True), PV("Fuel flow", "fuel_meter", "kg/h", 0, 1000, True, 0.2),
       PV("Feed rate", "feed_meter", "t/h", 0, 200, True)],
      {"feedback": [L(1.7, 7, 1)], "cascade": [L(1.9, 7, 1), L(0.6, 0.12)], "cascade-ff": [L(1.9, 7, 1), L(0.6, 0.12)],
       "ff-add": [L(1.7, 7, 1)], "ff-multiply": [L(1.7, 7, 1)]},
      params={"ff-add": dict(source="LOAD1", gain=0.9), "cascade-ff": dict(source="PV3", gain=0.9),
              "ff-multiply": dict(source="LOAD1", gain=1.0, reference=50)}, mv0=(45, 50),
      tunables=[T("Tube lag, min", "tubes", "tau"), T("Dead time, min", "transfer", "theta"),
                T("Fuel valve stiction, %", "fuel_valve", "stiction")])

model("dryer", "Belt dryer (long dead time)", "Moisture is measured long after the heat is applied: dead time is twice the "
      "lag. An ordinary PI must be slow; compare a Smith predictor, IMC, Dahlin or MPC.",
      [V("steam", "MV1", tau=0.1), B("bed", "lag", "steam", gain=1.2, tau=3), B("belt", "deadtime", "bed", theta=6),
       B("wet", "lag", "LOAD1", gain=0.6, tau=3), B("pv", "sum", {"a": "belt", "b": "wet"}, kb=-1, bias=20)],
      [PV("Dryness", "pv", "%", 0, 100, noise=0.05)],
      {"feedback": [L(0.3, 4.2)], "smith": [L(1.6, 3.1)]}, trend=120, dt=0.04,
      params={k: dict(Km=1.2, tau=3.1, theta=6.05, **x) for k, x in (("smith", {}), ("imc", dict(lam=2.5)), ("dahlin", dict(lam=2.5)))}
      | {"mpc": dict(sample=0.5, horizon=60)},
      tunables=[T("Dead time, min", "belt", "theta"), T("Bed lag, min", "bed", "tau"), T("Process gain", "bed", "gain")])

model("blend", "Two-stream blending", "PV2 is an uncontrolled (wild) stream set by LOAD1; the valve controls the additive "
      "stream PV1. Hold the ratio as the wild flow wanders.",
      [V("valve", "MV1", tau=0.05), E("additive", "a*sqrt(b/50)", "valve", "LOAD2"), B("add_meter", "lag", "additive", tau=0.04),
       B("wild_meter", "lag", "LOAD1", tau=0.05),
       E("composition", "100*(0.2*a)/max(1,0.2*a+4*b)", "add_meter", "wild_meter"), B("mixer", "lag", "composition", tau=0.5)],
      [PV("Additive", "add_meter", "L/min", 0, 20, True, 0.15), PV("Wild flow", "wild_meter", "L/min", 0, 400, True, 0.15),
       PV("Additive share", "mixer", "%", 0, 20)],
      {"feedback": [L(0.6, 0.12)], "ratio": [L(0.6, 0.12)]}, params={"ratio": dict(ratio=0.05)}, dt=0.005, trend=10)

model("column", "Distillation column", "Reflux (MV1) and reboil (MV2) each affect both the top (PV1) and bottom (PV2) "
      "temperatures. Two PID loops fight each other; decouple them or use MPC. LOAD1 is feed rate.",
      [V("reflux", "MV1", tau=0.1), V("reboil", "MV2", tau=0.1),
       B("g11", "lag", "reflux", gain=1.2, tau=14), B("d11", "deadtime", "g11", theta=1),
       B("g12", "lag", "reboil", gain=-0.8, tau=17), B("d12", "deadtime", "g12", theta=2.5),
       B("g21", "lag", "reflux", gain=0.7, tau=12), B("d21", "deadtime", "g21", theta=5),
       B("g22", "lag", "reboil", gain=-1.3, tau=13), B("d22", "deadtime", "g22", theta=2),
       B("f1", "lag", "LOAD1", gain=0.4, tau=15), B("f2", "lag", "LOAD1", gain=0.6, tau=11),
       B("top", "sum", {"a": "d11", "b": "d12", "c": "f1"}, bias=10), B("bottom", "sum", {"a": "d21", "b": "d22", "c": "f2"}, bias=50)],
      [PV("Top purity index", "top", "%"), PV("Bottom purity index", "bottom", "%")],
      {"dual": [L(2.2, 12), L(1.2, 12, action="direct")], "decouple": [L(1.6, 13), L(1.1, 13, action="direct")],
       "decouple-inv": [L(2.0, 13), L(1.4, 13, action="direct")]},
      params={k: dict(d12=0.667, lead12=14, lag12=17, delay12=1.5, d21=0.538, lead21=13, lag21=12, delay21=3)
              for k in ("decouple", "decouple-inv")} | {"mpc": dict(cvs=2, mvs=2, sample=1.0, horizon=80)},
      trend=120, dt=0.05)

model("pump", "Pump with suction limit", "Hold discharge flow (PV1), but never let suction pressure (PV2) drop too low. "
      "Lower LOAD1 (supply) to make the constraint controller take over.",
      [V("valve", "MV1", tau=0.05), B("flow", "lag", "valve", gain=1.0, tau=0.08),
       E("suction", "20+1.2*a-0.6*b", "LOAD1", "flow"), B("line", "lag", "suction", tau=0.3)],
      [PV("Discharge flow", "flow", "m³/h", 0, 100, noise=0.2), PV("Suction press.", "line", "kPa", 0, 200, True, 0.2)],
      {"override": [L(0.6, 0.15), L(1.2, 0.35, action="direct", pv_tracking=False, sp=35)], "feedback": [L(0.6, 0.15)]}, dt=0.01, trend=15)

model("drum", "Boiler drum level", "Level shrinks and swells: extra steam demand (LOAD1) makes the level rise before it falls. "
      "PV2 is feedwater flow, PV3 is steam flow, LOAD2 is feedwater header pressure.",
      [V("fw_valve", "MV1", tau=0.06), E("fw", "a*sqrt((20+1.6*b)/100)", "fw_valve", "LOAD2"),
       B("fw_meter", "lag", "fw", tau=0.05), B("steam", "lag", "LOAD1", tau=0.15),
       B("net", "sum", {"a": "fw_meter", "b": "steam"}, kb=-1), B("mass", "integrator", "net", gain=0.1),
       B("steam_slow", "lag", "steam", tau=1.2), B("fw_slow", "lag", "fw_meter", tau=1.0),
       B("level", "sum", {"a": "mass", "b": "steam", "c": "steam_slow", "d": "fw_slow"}, kb=0.35, kc=-0.35, kd=1.0),
       B("shrink", "sum", {"a": "level", "b": "fw_meter", "c": "fw_slow"}, kb=-0.15, kc=-0.85)],
      [PV("Drum level", "shrink", "mm", -250, 250, True, 0.1), PV("Feedwater", "fw_meter", "t/h", 0, 400, True, 0.2),
       PV("Steam flow", "steam", "t/h", 0, 400, True, 0.2)],
      {"feedback": [L(1.5, 20)], "cascade": [L(1.8, 15), L(0.6, 0.12)], "cascade-ff": [L(1.8, 15), L(0.6, 0.12)]},
      params={"cascade-ff": dict(source="PV3", gain=1.0)}, dt=0.01, trend=30)

model("reactor", "Exothermic reactor (unstable)", "A stirred reactor held at an open-loop unstable point: in manual it runs "
      "away or dies out. MV1 is coolant, LOAD1 feed temperature. Its gain and even its stability vary with temperature.",
      [V("coolant", "MV1", tau=0.03), B("jacket", "lag", "coolant", gain=-0.8, tau=0.05), B("feed_t", "lag", "LOAD1", gain=0.2, tau=0.2),
       E("rate", "7.2e10*exp(-8750/max(250,a))*max(0,b)", "temp", "conc"),
       E("dconc", "1-a-b", "conc", "rate"), B("conc", "integrator", "dconc", initial=0.5, low=0, high=1),
       E("dtemp", "(340+c-a)+209.2*b+2.092*(340+d-a)", "temp", "rate", "feed_t", "jacket"),
       B("temp", "integrator", "dtemp", initial=350, low=280, high=500),
       B("trip", "compare", {"a": "temp"}, threshold=385, deadband=3)],
      [PV("Reactor temp", "temp", "K", 300, 400, noise=0.05), PV("Concentration", "conc", "mol/L", 0, 1)],
      {"feedback": [L(5, 1.5, 0.1, action="direct")]}, dt=0.005, trend=20, start_auto=True,
      dos=[dict(name="High temperature", source="trip")])

model("ph", "pH neutralisation", "Base (MV1) neutralises an acid stream (LOAD1). Near pH 7 the process gain is several times "
      "higher than away from it, which is what gain scheduling is for.",
      [V("base", "MV1", tau=0.05), B("acid", "lag", "LOAD1", tau=0.1), B("excess", "sum", {"a": "base", "b": "acid"}, kb=-1),
       B("tank", "lag", "excess", tau=2.5), B("mixing", "deadtime", "tank", theta=0.25),
       E("titration", "7+1.3*asinh(a/1.5)", "mixing"), B("probe", "lag", "titration", tau=0.15)],
      [PV("pH", "probe", "pH", 0, 14, noise=0.1)],
      {"feedback": [L(0.45, 2.5, schedule=True, zones=[[30, 4, 1, 1], [42, 2, 1, 1], [58, 1, 1, 1], [70, 2, 1, 1], [100, 4, 1, 1]])]},
      dt=0.01, trend=30, mv0=(50, 50))

model("jacket", "Batch vessel with heating and cooling", "MV1 is cooling water, MV2 is steam. One controller works both valves "
      "by split range. LOAD1 is reaction heat.",
      [V("water", "MV1", tau=0.1), V("steam", "MV2", tau=0.1),
       B("duty", "sum", {"a": "water", "b": "steam", "c": "LOAD1"}, ka=-0.8, kb=0.9, kc=0.5, bias=25),
       B("vessel", "lag", "duty", tau=10), B("wall", "lag", "vessel", tau=1.2), B("probe", "deadtime", "wall", theta=0.5)],
      [PV("Vessel temp", "probe", "°C", 20, 120, True, 0.05)], {"split-range": [L(2.5, 10, 1)]},
      mv0=(0, 20), load0=(20, 50))

model("vent", "Header with big and small valves", "A small quick valve (MV1) and a large slow one (MV2) feed the same header. "
      "Valve position control keeps the small one in mid-range.",
      [V("trim", "MV1", tau=0.05), V("bulk", "MV2", tau=1.0, stiction=1.0),
       B("supply", "sum", {"a": "trim", "b": "bulk", "c": "LOAD1"}, ka=0.3, kb=1.2, kc=-0.8, bias=15), B("header", "lag", "supply", tau=0.6)],
      [PV("Header pressure", "header", "kPa", 0, 500, True, 0.1)],
      {"midrange": [L(3, 0.6), L(0.1, 2.0, action="direct")], "feedback": [L(3, 0.6)]}, dt=0.01, trend=30)

model("exchanger", "Heat exchanger (variable dynamics)", "Gain, lag and dead time all shrink as throughput (LOAD1) rises, so one "
      "tuning cannot suit every rate.",
      [V("steam", "MV1", tau=0.1), B("flow", "lag", "LOAD1", tau=0.3), E("gain", "50*a/max(10,b)", "steam", "flow"),
       E("tau", "200/max(10,a)", "flow"), E("theta", "60/max(10,a)", "flow"),
       B("tubes", "lag", {"in": "gain", "tau": "tau"}), B("pipe", "deadtime", {"in": "tubes", "theta": "theta"})],
      [PV("Outlet temp", "pipe", "°C", 20, 120, True, 0.05)],
      {"feedback": [L(1.2, 4)], "ff-multiply": [L(1.2, 4)]}, params={"ff-multiply": dict(reference=50)}, trend=45)


def catalogue():
    return [dict(key=k, name=m["name"], description=m["description"], setups=list(m["setups"])) for k, m in MODELS.items()]
