"""Loopback kiosk. Static home and a narrow, same-origin lesson flow."""
import json
import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# The Windows task uses -I -S. Only the admin-managed site directory is trusted.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from lessons import Desk, Problem, School
from scanner import Scanner

ADDRESS = ("127.0.0.1", 19997)
WEB = Path(__file__).resolve().parent / "web"
TEAM = WEB.parent / "team"
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/home.css": ("home.css", "text/css; charset=utf-8"),
    "/home.js": ("home.js", "text/javascript; charset=utf-8"),
    "/booking.js": ("booking.js", "text/javascript; charset=utf-8"),
    "/booking.css": ("booking.css", "text/css; charset=utf-8"),
    "/qrcode.min.js": ("qrcode.min.js", "text/javascript; charset=utf-8"),
    "/logo-color.png": ("logo-color.png", "image/png"),
    "/ski-slope-background.webp": ("ski-slope-background.webp", "image/webp"),
    "/inter.woff2": ("inter.woff2", "font/woff2"),
    **{f"/{name}.jpg": (f"{name}.jpg", "image/jpeg")
       for name in ("school", "individual", "groups", "passes", "gifts")},
}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; "
       "img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
       "form-action 'none'; base-uri 'none'; object-src 'none'")


def team_assets(directory):
    """Only serve complete public profiles and their numbered local photos."""
    manifest = "application/json; charset=utf-8"
    try:
        profiles = json.loads((directory / "profiles.json").read_text(encoding="utf-8"))
        if not isinstance(profiles, list) or not 1 <= len(profiles) <= 200:
            raise ValueError
        assets = {}
        for index, person in enumerate(profiles):
            if (not isinstance(person, dict) or set(person) != {"name", "description", "sports", "senior", "kids"}
                    or not isinstance(person["name"], str) or not 1 <= len(person["name"]) <= 64
                    or not isinstance(person["description"], str) or len(person["description"]) > 4000
                    or not isinstance(person["senior"], bool) or not isinstance(person["kids"], bool)
                    or not isinstance(person["sports"], list) or not 1 <= len(person["sports"]) <= 2
                    or any(s not in ("Горные лыжи", "Сноуборд") for s in person["sports"])):
                raise ValueError
            data = (directory / f"{index}.jpg").read_bytes()
            if not data.startswith(b"\xff\xd8\xff") or len(data) > 2_000_000:
                raise ValueError
            assets[f"/team/{index}.jpg"] = ("image/jpeg", data)
        assets["/team.json"] = (manifest, json.dumps(profiles, ensure_ascii=False).encode("utf-8"))
        return assets
    except (OSError, ValueError):
        return {"/team.json": (manifest, b"[]")}


class Home(BaseHTTPRequestHandler):
    server_version = "Krylo"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(4)

    def log_message(self, *_):
        pass

    def do_GET(self):
        self.respond(True)

    def do_HEAD(self):
        self.respond(False)

    def do_POST(self):
        host = "%s:%d" % self.server.server_address
        if self.path not in {"/lessons/" + name for name in
                             ("catalog", "options", "quote", "arm", "read", "confirm", "cancel")}:
            self.send_error(404)
            return
        if (self.headers.get_all("Host") != [host] or self.headers.get_all("Origin") != ["http://" + host]
                or self.headers.get_all("Content-Type") != ["application/json"]
                or self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1):
            self.send_error(403)
            return
        action = self.path.split("/")[-1]
        status = 200
        try:
            size = int(self.headers["Content-Length"])
            if not 2 <= size <= 2048:
                raise ValueError
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError
            result = self.server.desk.handle(action, data)
        except Problem as error:
            status, result = 409, {"error": str(error)}
        except Exception:
            status, result = 400, {"error": "uncertain" if action == "confirm" else "invalid"}
        self.reply(status, "application/json; charset=utf-8", json.dumps(result).encode(), True)

    def respond(self, write):
        if self.headers.get_all("Host") != ["%s:%d" % self.server.server_address]:
            self.send_error(403)
            return
        if self.path not in self.server.assets:
            self.send_error(404)
            return
        mime, data = self.server.assets[self.path]
        self.reply(200, mime, data, write)

    def reply(self, status, mime, data, write):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        self.end_headers()
        if write:
            self.wfile.write(data)


class Kiosk(ThreadingHTTPServer):
    allow_reuse_address = sys.platform != "win32"

    def server_bind(self):
        if sys.platform == "win32":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def __init__(self, port=ADDRESS[1]):
        self.assets = {path: (mime, (WEB / file).read_bytes())
                       for path, (file, mime) in FILES.items()}
        self.assets.update(team_assets(TEAM))
        self.desk = Desk(School(json.loads(self.assets["/team.json"][1])), Scanner)
        super().__init__((ADDRESS[0], port), Home)

    def handle_error(self, request, client_address):
        # A visitor can leave while the widget responds. Never log request context.
        pass


if __name__ == "__main__":
    with Kiosk() as kiosk:
        kiosk.serve_forever()
