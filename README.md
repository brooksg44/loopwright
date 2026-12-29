# Loopwright

An open-source process control training simulator. It runs a simulated process in
real time (or up to 3000× faster) behind operator-style controller faceplates and
a strip-chart trend, so you can practise tuning, build advanced control
strategies, and design your own processes. MIT licensed; Python and numpy only.

Loopwright is an independent project with its own code, models, interface and
lessons. It is not affiliated with, or derived from, any commercial simulator, and
it does not read other products' model files.

## Start

    ./loopwright.sh

The script sets up a Python environment the first time (macOS and Linux). Or install it yourself:

    pip install .
    loopwright

Your browser opens at http://127.0.0.1:8420. The server listens only on your own
computer. With [uv](https://docs.astral.sh/uv/): `uv run loopwright`.

New to it? Open the **Lessons** tab and choose the first lesson.

## What is in it

**Strategies (16):** feedback, dual feedback, ratio, cascade, additive and
multiplicative feedforward, cascade + feedforward (three-element), override, forward
and inverted decoupling, split range, valve position control, Smith predictor,
internal model control, Dahlin, and constrained multivariable MPC (up to 4 PVs, 2 valves,
2 measured loads).

**Controller:** ideal, series and parallel PID; set point weighting; derivative and PV
filters; three anti-windup methods; output, rate and set point limits; set point ramp;
gap and error-squared control; gain scheduling (up to 5 zones); reverse output for
fail-open valves; scan interval; alarms; bumpless transfer throughout.

**Processes (14):** practice process, flow, level, fired heater, long dead time dryer,
blending, distillation column, pump with a suction limit, boiler drum, unstable
reactor, pH, heating/cooling vessel, big/small valves, variable-dynamics exchanger.

**Builder:** draw a process from about 30 block types (lags, dead time, valves with
stiction and backlash, logic, tables, safe arithmetic expressions and more), see live
values on every block, and start from a computed steady state.

**Tuning tools:** model fitting from any stretch of trend, a table of published tuning rules,
relay test, gain/phase margins, and an optimiser.

**Lessons (17):** guided exercises with questions and answers.

## Conventions

Time is in minutes. Controllers work in percent of span, so gain is %/%. In the
parallel form, gain, 1/reset and derivative act independently.

## Without the interface

    loopwright models
    loopwright run heater --minutes 120 --csv trend.csv

```python
from loopwright import Session

s = Session("heater", "cascade")
s.set_mode(1, "CAS")          # secondary first
s.set_mode(0, "AUTO")
s.set_sp(0, 320)              # engineering units
s.run(60)                     # simulated minutes
print(s.metrics[0].iae, s.history()["pv1"][-1])
```

## Model files

A model is JSON: `blocks` (`id`, `type`, `inputs`, `params`), `pvs` (`name`, `source`,
`units`, `low`, `high`, `percent`, `noise`), `mv0`, `load0`, `dt`, `trend`, and
optionally `tunables`, `dos` (lamps), `setups` and `settle`. Inputs refer to other
blocks or to `MV1`, `MV2`, `LOAD1`, `LOAD2`, `DI1`, `DI2`. `loopwright/library.py` has examples.

## Development

    uv venv && uv pip install -e '.[dev]' && .venv/bin/pytest
