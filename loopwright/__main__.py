"""Command line: ``loopwright`` opens the interface, ``loopwright run`` simulates."""
from __future__ import annotations

import argparse
import json
import sys
import threading
import webbrowser
from pathlib import Path

from . import library
from .session import Session


def main(argv=None):
    ap = argparse.ArgumentParser(prog="loopwright", description="Process control training simulator")
    ap.add_argument("--port", type=int, default=8420)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--open", metavar="FILE", help="start with a saved setup")
    sub = ap.add_subparsers(dest="cmd")
    r = sub.add_parser("run", help="simulate without the interface")
    r.add_argument("setup", help="a saved setup file or a library model name")
    r.add_argument("--minutes", type=float, default=60)
    r.add_argument("--csv", help="write the trend here")
    sub.add_parser("models", help="list the built-in processes")
    a = ap.parse_args(argv)

    def load(name):
        s = Session()
        if name in library.MODELS:
            s.load_model(name)
        else:
            s.restore(json.loads(Path(name).read_text()))
        return s
    try:
        if a.cmd == "models":
            for m in library.catalogue():
                print(f"{m['key']:10} {m['name']}")
            return
        if a.cmd == "run":
            s = load(a.setup).run(a.minutes)
            if a.csv:
                Path(a.csv).write_text(s.csv())
            for c, m in zip(s.strategy.loops, s.metrics):
                print(f"{c.name}: PV {c.pv:.2f} %  SP {c.sp:.2f} %  OUT {c.out:.2f} %  IAE {m.iae:.3g}")
            return
        s = load(a.open) if a.open else Session()
    except (OSError, ValueError) as e:
        sys.exit(f"loopwright: {e}")
    from .server import serve
    srv = serve(s, a.port)
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    print(f"Loopwright is running at {url}  (Ctrl+C to stop)")
    if not a.no_browser:
        threading.Timer(0.4, webbrowser.open, [url]).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
