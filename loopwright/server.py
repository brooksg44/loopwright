"""Local web server: static files, a small JSON API and the real-time clock."""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import blocks, library, strategies
from .pid import CHOICES, CONFIG, number

WEB = Path(__file__).parent / "web"
FILES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/trend.js": ("trend.js", "text/javascript"),
         "/builder.js": ("builder.js", "text/javascript"), "/lessons.js": ("lessons.js", "text/javascript"),
         "/style.css": ("style.css", "text/css")}
COMMANDS = {"load_model", "set_strategy", "set_mode", "set_sp", "set_out", "set_mv2", "tune", "set_bias", "set_param",
            "set_load", "set_di", "set_block", "set_noise", "reset_metrics", "start_relay", "stop_relay", "fit",
            "identify", "frequency", "optimise", "restore"}
RETURNS = {"fit", "frequency", "optimise"}
MAX_BODY = 8_000_000


class Clock(threading.Thread):
    """Advances the session in proportion to wall-clock time."""
    def __init__(self, session):
        super().__init__(daemon=True)
        self.s, self.error = session, None

    def run(self):
        last, owed = time.perf_counter(), 0.0
        while True:
            time.sleep(0.03)
            now = time.perf_counter()
            elapsed, last = min(0.25, now - last), now
            s = self.s
            if not s.running:
                owed = 0.0
                continue
            owed += elapsed * s.speed / 60 / s.proc.dt
            n, stop = int(owed), now + 0.05
            owed -= n
            try:
                while n > 0 and time.perf_counter() < stop:   # drop time rather than fall behind
                    s.step(min(n, 20))
                    n -= 20
            except Exception as e:      # keep the interface alive and show why it stopped
                s.running = False
                s._changed(f"Simulation stopped: {type(e).__name__}: {e}")


def make_handler(session, port):
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a): ...

        def reply(self, body, kind="application/json", code=200, name=None):
            if not isinstance(body, bytes):
                body = body.encode() if isinstance(body, str) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:")
            if name:
                self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.end_headers()
            self.wfile.write(body)

        def allowed(self):
            """Refuse other web sites (DNS rebinding, cross-site requests)."""
            origin = self.headers.get("Origin")
            ok = self.headers.get("Host") in hosts and (origin is None or urlparse(origin).netloc in hosts)
            if not ok:
                self.close_connection = True
                self.reply({"error": "forbidden"}, code=403)
            return ok

        def do_GET(self):
            if not self.allowed():
                return
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if u.path in FILES:
                f, kind = FILES[u.path]
                self.reply((WEB / f).read_bytes(), kind)
            elif u.path == "/api/catalogue":
                self.reply(dict(models=library.catalogue(), strategies=strategies.catalogue(), blocks=blocks.catalogue(),
                                config=CONFIG, choices=CHOICES))
            elif u.path == "/api/state":
                self.reply(session.state())
            elif u.path == "/api/live":
                try:
                    since, epoch = int(q.get("since", 0)), int(q.get("epoch", -1))
                except ValueError:
                    return self.reply({"error": "bad query"}, code=400)
                self.reply(session.live(since, epoch))
            elif u.path == "/api/inspect":
                self.reply(session.inspect())
            elif u.path == "/api/responses":
                S = getattr(session.strategy, "S", None)
                self.reply(None if S is None else S.tolist())
            elif u.path == "/api/save":
                self.reply(json.dumps(session.save(), indent=1), name="setup.loopwright.json")
            elif u.path == "/api/csv":
                self.reply(session.csv(), "text/csv", name="loopwright-trend.csv")
            else:
                self.reply({"error": "not found"}, code=404)

        def do_POST(self):
            if not self.allowed():
                return
            try:
                n = int(self.headers.get("Content-Length", 0))
            except ValueError:
                n = -1
            if not 0 <= n <= MAX_BODY or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                self.close_connection = True
                return self.reply({"error": "send JSON"}, code=400)
            try:
                d = json.loads(self.rfile.read(n))
                cmd, args = d["cmd"], d.get("args") or {}
                result = None
                if cmd == "run":
                    session.running = bool(args.get("on"))
                    session._changed()
                elif cmd == "speed":
                    session.speed = min(6000.0, max(1.0, number(args.get("value"))))
                    session._changed()
                elif cmd == "advance":
                    session.run(min(1000.0, max(0.0, number(args.get("minutes")))))
                elif cmd in COMMANDS:
                    r = getattr(session, cmd)(**args)
                    result = r if cmd in RETURNS else None
                else:
                    raise ValueError("unknown command")
                self.reply({"ok": True, "result": result, "state": session.state()})
            except (ValueError, TypeError, KeyError, RecursionError) as e:
                self.reply({"error": str(e) or "bad request"}, code=400)

    return Handler


def serve(session, port=8420):
    """Create (but do not start) the server on the first free port."""
    for p in [port] if port == 0 else range(port, port + 20):
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", p), BaseHTTPRequestHandler)
            break
        except OSError:
            continue
    else:
        raise SystemExit(f"no free port between {port} and {port + 19}")
    srv.daemon_threads = True
    srv.RequestHandlerClass = make_handler(session, srv.server_address[1])
    Clock(session).start()
    return srv
