"""LocalLink: a local phone pairing page and a loopback-only PC dashboard."""
import argparse
import ipaddress
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from collections import deque
from io import BytesIO
from pathlib import Path

import qrcode
from qrcode.image.pure import PyPNGImage
from flask import Flask, abort, jsonify, make_response, render_template, request
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parent
LAN_RANGES = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "127.0.0.0/8")))


def allowed_ip(address):
    try:
        ip = ipaddress.ip_address(address)
        return any(ip in net for net in LAN_RANGES)
    except ValueError:
        return False


def host_name():
    return request.host.split(":", 1)[0].lower()


def lan_ips():
    addresses = set()
    primary = None
    try:
        addresses.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    # A UDP connect determines the local route; it does not transmit a packet.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 9))
            primary = sock.getsockname()[0]
            addresses.add(primary)
    except OSError:
        pass
    ips = sorted(ip for ip in addresses if allowed_ip(ip) and not ip.startswith("127."))
    # Put the default-route address first so virtual adapters (Hyper-V, Docker) are not the default QR target.
    if primary in ips:
        ips.remove(primary)
        ips.insert(0, primary)
    return ips


ENDPOINT_RE = re.compile(r"(\d{1,3}(?:\.\d{1,3}){3}):(\d{1,5})")
CODE_RE = re.compile(r"\d{6}")


def parse_endpoint(value):
    """Validate a wireless-debugging endpoint: a private/LAN IPv4 address and a port."""
    message = "Enter the phone address as IP:port on your local network, for example 192.168.1.20:37099."
    match = ENDPOINT_RE.fullmatch(value.strip()) if isinstance(value, str) else None
    if not match or not allowed_ip(match.group(1)) or not 1024 <= int(match.group(2)) <= 65535:
        raise ValueError(message)
    return f"{match.group(1)}:{int(match.group(2))}"


def find_adb(explicit=None):
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_file():
            raise ValueError("ADB executable not found: " + str(path))
        return str(path.resolve())
    for folder in (ROOT / "platform-tools", ROOT):
        for name in ("adb.exe", "adb"):
            candidate = folder / name
            if candidate.is_file():
                return str(candidate)
    return _which("adb")


# Homebrew installs here on macOS; a Terminal or launcher PATH may not include it.
EXTRA_TOOL_DIRS = ("/opt/homebrew/bin", "/usr/local/bin")


def _which(name):
    found = shutil.which(name)
    if found or sys.platform == "win32":
        return found
    return shutil.which(name, path=os.pathsep.join(EXTRA_TOOL_DIRS))


def scrcpy_install_hint():
    if sys.platform == "darwin":
        return "brew install scrcpy android-platform-tools"
    if sys.platform == "win32":
        return "winget install Genymobile.scrcpy"
    return "your package manager (for example: sudo apt install scrcpy)"


def find_scrcpy(explicit=None):
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_file():
            raise ValueError("scrcpy executable not found: " + str(path))
        return str(path.resolve())
    for folder in (ROOT / "scrcpy", ROOT):
        for name in ("scrcpy.exe", "scrcpy"):
            candidate = folder / name
            if candidate.is_file():
                return str(candidate)
    found = _which("scrcpy")
    if found:
        return found
    # winget installs scrcpy as a portable package that may not be on this process's PATH yet.
    packages = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    if packages.is_dir():
        for match in sorted(packages.glob("Genymobile.scrcpy*/**/scrcpy.exe")):
            return str(match)
    return None


def _quiet():
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if hasattr(subprocess, "CREATE_NO_WINDOW") else {}


_PS_TABLE = (
    "$p = Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,ExecutablePath,CommandLine,"
    "@{n='Started';e={$_.CreationDate.ToString('s')}};"
    "$l = Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Select-Object LocalPort,OwningProcess;"
    "ConvertTo-Json -Compress -Depth 3 @{procs=@($p);listeners=@($l)}"
)


def process_table():
    """Return (processes, listeners): process dicts with pid/ppid/exe/cmd/started, and {port, pid} listeners."""
    try:
        if os.name == "nt":
            out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS_TABLE],
                                 capture_output=True, timeout=30, **_quiet()).stdout.decode("utf-8", "replace")
            raw = json.loads(out)
            procs = [{"pid": p["ProcessId"], "ppid": p["ParentProcessId"], "exe": p.get("ExecutablePath") or "",
                      "cmd": p.get("CommandLine") or "", "started": p.get("Started") or ""} for p in raw.get("procs", [])]
            listeners = [{"port": l["LocalPort"], "pid": l["OwningProcess"]} for l in raw.get("listeners", [])]
            return procs, listeners
        ps_out = subprocess.run(["ps", "-eo", "pid=,ppid=,args="], capture_output=True, timeout=15).stdout.decode("utf-8", "replace")
        procs = parse_ps(ps_out)
        listeners, cwds = [], {}
        try:  # lsof ships with macOS; ps alone has no ports or working directory
            lsof_out = subprocess.run(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-Fpn"], capture_output=True, timeout=15).stdout.decode("utf-8", "replace")
            listeners = parse_lsof_listeners(lsof_out)
            app_pids = [str(p["pid"]) for p in procs if "app.py" in p["cmd"].lower()]
            if app_pids:
                cwd_out = subprocess.run(["lsof", "-a", "-d", "cwd", "-Fpn", "-p", ",".join(app_pids)], capture_output=True, timeout=15).stdout.decode("utf-8", "replace")
                cwds = parse_lsof_cwd(cwd_out)
        except (OSError, subprocess.TimeoutExpired):
            pass
        for p in procs:
            p["exe"] = cwds.get(p["pid"], "")  # working directory stands in for the executable path
        return procs, listeners
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, AttributeError):
        return [], []


def parse_ps(text):
    procs = []
    for line in text.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            procs.append({"pid": int(parts[0]), "ppid": int(parts[1]), "exe": "", "cmd": parts[2], "started": ""})
    return procs


def _lsof_fields(text):
    """Yield (pid, name) pairs from `lsof -Fpn` output (p<pid> lines followed by n<name> lines)."""
    pid = None
    for line in text.splitlines():
        if line.startswith("p") and line[1:].isdigit():
            pid = int(line[1:])
        elif line.startswith("n") and pid is not None:
            yield pid, line[1:]


def parse_lsof_listeners(text):
    out = []
    for pid, name in _lsof_fields(text):
        port = name.rsplit(":", 1)[-1]
        if port.isdigit():
            out.append({"port": int(port), "pid": pid})
    return out


def parse_lsof_cwd(text):
    return {pid: name for pid, name in _lsof_fields(text)}


def find_instances(ports=(), table=None):
    """Other LocalLink copies on this PC (never this process or the launcher that started it)."""
    procs, listeners = table if table is not None else process_table()
    by_pid = {p["pid"]: p for p in procs}
    root = str(ROOT).lower()

    def is_app(p):
        return "app.py" in p["cmd"].lower()

    def looks_like_locallink(p):
        return is_app(p) and (root in p["cmd"].lower() or p["exe"].lower().startswith(root))

    found = {p["pid"] for p in procs if looks_like_locallink(p)}
    ours = {l["pid"] for l in listeners if l["port"] in ports}
    found |= {pid for pid in ours if pid in by_pid and is_app(by_pid[pid])}
    grew = True
    while grew:  # include children and launcher parents of anything found (venv launcher + real python)
        grew = False
        for p in procs:
            if p["pid"] not in found and is_app(p) and (p["ppid"] in found or any(q["ppid"] == p["pid"] for q in procs if q["pid"] in found)):
                found.add(p["pid"])
                grew = True
    me = {os.getpid()}
    parent = by_pid.get(os.getppid())
    while parent and is_app(parent) and parent["pid"] not in me:  # our own venv launcher
        me.add(parent["pid"])
        parent = by_pid.get(parent["ppid"])
    result = []
    for pid in sorted(found - me):
        p = by_pid[pid]
        result.append({"pid": pid, "parent": p["ppid"], "started": p["started"].replace("T", " "),
                       "ports": sorted({l["port"] for l in listeners if l["pid"] == pid}), "command": p["cmd"][:200]})
    return result


def terminate(pid):
    if os.name == "nt":
        try:
            return subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], capture_output=True, timeout=15, **_quiet()).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False
    try:
        os.kill(int(pid), signal.SIGTERM)
        return True
    except OSError:
        return False


def kill_instances(pids, ports=()):
    """Kill only processes that a fresh search reports as other LocalLink copies. Returns (killed, refused)."""
    allowed = {i["pid"] for i in find_instances(ports)}
    killed, refused = [], []
    for pid in pids:
        if pid in allowed and terminate(pid):
            killed.append(pid)
        else:
            refused.append(pid)
    return killed, refused


def port_in_use(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def claim_ports(ports, kill_existing=False):
    """Make sure the app's ports are free. Returns (killed_pids, busy_ports, other_instances)."""
    others = find_instances(ports)
    killed = []
    if others and kill_existing:
        killed, _ = kill_instances([i["pid"] for i in others], ports)
        for _ in range(20):
            if not any(port_in_use(p) for p in ports):
                break
            time.sleep(0.25)
        others = find_instances(ports)
    return killed, [p for p in ports if port_in_use(p)], others


class Hub:
    def __init__(self, adb=None, scrcpy=None):
        self.lock = threading.RLock()
        self.capture_lock = threading.Lock()
        self.adb = adb
        self.scrcpy = scrcpy
        self.mirrors = {}
        self.pin = self.new_pin()
        self.csrf = secrets.token_urlsafe(32)
        self.devices = {}
        self.attempts = deque()
        self.screen_serial = None

    @staticmethod
    def new_pin():
        return f"{secrets.randbelow(1000000):06d}"

    def prune(self):
        now = time.monotonic()
        for key, item in list(self.devices.items()):
            if now - item["seen"] > 900:
                del self.devices[key]
        while self.attempts and now - self.attempts[0] > 60:
            self.attempts.popleft()

    def command(self, args, timeout=10):
        if not self.adb:
            raise RuntimeError("ADB not found. Install Android Platform Tools or place platform-tools beside app.py.")
        options = {}
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            options["creationflags"] = subprocess.CREATE_NO_WINDOW
        try:
            output = subprocess.run([self.adb, *args], capture_output=True, timeout=timeout, **options)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError("ADB command failed or timed out: " + str(exc)) from exc
        if output.returncode:
            raise RuntimeError(output.stderr.decode("utf-8", "replace").strip()[:500] or "ADB command failed.")
        return output.stdout

    def adb_devices(self):
        output = self.command(["devices", "-l"]).decode("utf-8", "replace")
        devices = []
        for line in output.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1] in ("device", "offline", "unauthorized", "recovery", "sideload"):
                model = next((p[6:] for p in parts[2:] if p.startswith("model:")), "")
                devices.append({"serial": parts[0], "state": parts[1], "model": model})
        return devices

    def pair(self, endpoint, code):
        output = self.command(["pair", endpoint, code], timeout=30).decode("utf-8", "replace").strip()
        # adb can exit 0 on a failed pairing, so confirm the success text.
        if "successfully paired" not in output.lower():
            raise RuntimeError(output[:300] or "Pairing failed. Check the code and that the pairing dialog is still open on the phone.")
        return output

    def connect(self, endpoint):
        output = self.command(["connect", endpoint], timeout=15).decode("utf-8", "replace").strip()
        # adb connect exits 0 even when it fails ("failed to connect to ...").
        if not output.lower().startswith(("connected to", "already connected to")):
            raise RuntimeError(output[:300] or "Connect failed. Check the Wireless debugging address and port on the phone.")
        return output

    def mirror_serials(self):
        with self.lock:
            for serial, (proc, log) in list(self.mirrors.items()):
                if proc.poll() is not None:
                    log.close()
                    del self.mirrors[serial]
            return sorted(self.mirrors)

    def start_mirror(self, serial, view_only=False):
        """Open a live scrcpy window for an authorized device. Returns a status message."""
        if not self.scrcpy:
            raise RuntimeError("scrcpy was not found. Install it with: " + scrcpy_install_hint())
        self.validate_serial(serial)
        if serial in self.mirror_serials():
            return "A live mirror window is already open for this device."
        command = [self.scrcpy, "-s", serial, "--window-title", "LocalLink mirror " + serial]
        if view_only:
            command.append("--no-control")
        # Make scrcpy use the same adb as LocalLink so the wireless connection is not dropped by a version-mismatch restart.
        env = dict(os.environ, ADB=self.adb)
        options = {"creationflags": subprocess.CREATE_NO_WINDOW} if hasattr(subprocess, "CREATE_NO_WINDOW") else {}
        log = tempfile.TemporaryFile()
        try:
            proc = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env, **options)
        except OSError as exc:
            log.close()
            raise RuntimeError("Could not start scrcpy: " + str(exc)) from exc
        try:
            proc.wait(timeout=2.5)
        except subprocess.TimeoutExpired:
            with self.lock:
                self.mirrors[serial] = (proc, log)
            return "Live mirror window opened. Close the window to stop it."
        log.seek(0)
        text = log.read().decode("utf-8", "replace").strip()
        log.close()
        raise RuntimeError(("scrcpy exited: " + text[-300:]) if text else "scrcpy exited immediately.")

    def stop_mirrors(self):
        with self.lock:
            items = list(self.mirrors.values())
            self.mirrors.clear()
        for proc, log in items:
            if proc.poll() is None:
                proc.terminate()
            log.close()

    def validate_serial(self, serial):
        if not isinstance(serial, str) or not any(d["serial"] == serial and d["state"] == "device" for d in self.adb_devices()):
            raise RuntimeError("Select an authorized, connected Android device.")


def apps(hub, phone_port=8080, admin_port=8081, usb_only=False):
    phone = Flask("locallink_phone", template_folder=str(ROOT / "templates"), static_folder=str(ROOT / "static"))
    admin = Flask("locallink_admin", template_folder=str(ROOT / "templates"), static_folder=str(ROOT / "static"))
    for app in (phone, admin):
        app.config.update(MAX_CONTENT_LENGTH=8192, JSON_SORT_KEYS=False)

        @app.after_request
        def security(response):
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
            return response

    @phone.before_request
    def phone_guard():
        if not allowed_ip(request.remote_addr) or not (allowed_ip(host_name()) or host_name() == "localhost"):
            abort(403)
        if request.method == "POST":
            # Cross-origin pages cannot send the required custom header without a CORS preflight.
            if request.headers.get("X-LocalLink") != "1":
                abort(403)
            origin = request.headers.get("Origin")
            if origin and origin != request.host_url.rstrip("/"):
                abort(403)

    @admin.before_request
    def admin_guard():
        if request.remote_addr != "127.0.0.1" or request.host not in (f"127.0.0.1:{admin_port}", f"localhost:{admin_port}"):
            abort(403)
        if request.path.startswith("/api/") and not secrets.compare_digest(request.headers.get("X-Admin-Key", ""), hub.csrf):
            abort(403)
        if request.method == "POST":
            origin = request.headers.get("Origin")
            if origin and origin != request.host_url.rstrip("/"):
                abort(403)

    def data():
        return request.get_json(silent=True) or {}

    def phone_token():
        return request.cookies.get("locallink_phone", "")

    @phone.get("/")
    def phone_home():
        return render_template("phone.html")

    @phone.post("/api/pair")
    def pair():
        body = data()
        if not isinstance(body, dict):
            return jsonify(error="Invalid request."), 400
        name = str(body.get("name", "")).strip()[:50] or "My phone"
        code = str(body.get("pin", ""))
        with hub.lock:
            hub.prune()
            if len(hub.attempts) >= 12:
                return jsonify(error="Too many attempts. Try again in one minute."), 429
            hub.attempts.append(time.monotonic())
            if not secrets.compare_digest(code.encode("utf-8"), hub.pin.encode("utf-8")):
                return jsonify(error="Incorrect pairing code."), 403
            previous = phone_token()
            if previous in hub.devices:
                del hub.devices[previous]
            if len(hub.devices) >= 20:
                return jsonify(error="Device limit reached. Ask the PC operator to disconnect a device."), 409
            token = secrets.token_urlsafe(32)
            hub.devices[token] = {"id": secrets.token_hex(8), "name": name, "ip": request.remote_addr, "status": "pending", "seen": time.monotonic(), "pings": 0}
        response = jsonify(status="pending")
        response.set_cookie("locallink_phone", token, httponly=True, samesite="Strict", max_age=86400)
        return response

    @phone.get("/api/status")
    def phone_status():
        with hub.lock:
            hub.prune()
            item = hub.devices.get(phone_token())
            if not item:
                return jsonify(status="unpaired")
            item["seen"] = time.monotonic()
            return jsonify(status=item["status"], name=item["name"], pings=item["pings"])

    @phone.post("/api/ping")
    def ping():
        with hub.lock:
            hub.prune()
            item = hub.devices.get(phone_token())
            if not item or item["status"] != "approved":
                return jsonify(error="Approval required."), 403
            item["seen"] = time.monotonic()
            item["pings"] += 1
            return jsonify(ok=True, pings=item["pings"])

    @phone.post("/api/disconnect")
    def disconnect():
        with hub.lock:
            hub.devices.pop(phone_token(), None)
        response = jsonify(ok=True)
        response.delete_cookie("locallink_phone")
        return response

    def qr_addresses():
        return ([] if usb_only else lan_ips()) + ["127.0.0.1"]

    @admin.get("/")
    def dashboard():
        addresses = qr_addresses()
        return render_template(
            "admin.html", key=hub.csrf, phone_port=phone_port,
            urls=[f"http://{ip}:{phone_port}" for ip in addresses if ip != "127.0.0.1"],
            qr_options=[{"ip": ip, "url": f"http://{ip}:{phone_port}", "mode": "USB loopback" if ip == "127.0.0.1" else "Wi-Fi"} for ip in addresses],
            usb_only=usb_only, adb_available=bool(hub.adb), scrcpy_available=bool(hub.scrcpy),
            scrcpy_hint=scrcpy_install_hint(),
        )

    @admin.get("/qr/<address>")
    def connection_qr(address):
        # Only encode the phone server's actual local addresses. No PIN, session
        # token or admin URL is embedded; approval is still required.
        if address not in qr_addresses():
            abort(404)
        url = f"http://{address}:{phone_port}"
        image = qrcode.make(url, image_factory=PyPNGImage, box_size=8, border=4)
        buffer = BytesIO()
        image.save(buffer)
        return make_response(buffer.getvalue(), 200, {"Content-Type": "image/png"})

    @admin.get("/api/state")
    def state():
        with hub.lock:
            hub.prune()
            items = [{k: v for k, v in item.items() if k != "seen"} | {"age": int(time.monotonic() - item["seen"])} for item in hub.devices.values()]
            return jsonify(pin=hub.pin, devices=items, screen=hub.screen_serial, mirrors=hub.mirror_serials())

    @admin.post("/api/rotate")
    def rotate():
        with hub.lock:
            hub.pin = hub.new_pin()
            for token, item in list(hub.devices.items()):
                if item["status"] == "pending":
                    del hub.devices[token]
        return jsonify(ok=True)

    @admin.post("/api/device")
    def device():
        body = data()
        if not isinstance(body, dict) or body.get("action") not in ("approve", "disconnect"):
            return jsonify(error="Invalid action."), 400
        with hub.lock:
            hub.prune()
            for token, item in list(hub.devices.items()):
                if item["id"] == body.get("id"):
                    if body["action"] == "approve":
                        item["status"] = "approved"
                    else:
                        del hub.devices[token]
                    return jsonify(ok=True)
        return jsonify(error="Device no longer present."), 404

    @admin.get("/api/adb")
    def adb_list():
        try:
            return jsonify(devices=hub.adb_devices())
        except RuntimeError as exc:
            return jsonify(error=str(exc)), 503

    @admin.post("/api/adb/pair")
    def adb_pair():
        body = data()
        if not isinstance(body, dict):
            return jsonify(error="Invalid request."), 400
        code = str(body.get("code", "")).strip()
        if not CODE_RE.fullmatch(code):
            return jsonify(error="The pairing code is six digits."), 400
        try:
            endpoint = parse_endpoint(body.get("endpoint"))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        try:
            return jsonify(ok=True, message=hub.pair(endpoint, code))
        except RuntimeError as exc:
            return jsonify(error=str(exc)), 502

    @admin.post("/api/adb/connect")
    def adb_connect():
        body = data()
        if not isinstance(body, dict):
            return jsonify(error="Invalid request."), 400
        try:
            endpoint = parse_endpoint(body.get("endpoint"))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        try:
            return jsonify(ok=True, message=hub.connect(endpoint))
        except RuntimeError as exc:
            return jsonify(error=str(exc)), 502

    @admin.post("/api/mirror")
    def mirror():
        body = data()
        if not isinstance(body, dict):
            return jsonify(error="Invalid request."), 400
        view_only = body.get("view_only", False)
        if not isinstance(view_only, bool):
            return jsonify(error="Invalid request."), 400
        serial = body.get("serial")
        try:
            return jsonify(ok=True, message=hub.start_mirror(serial, view_only))
        except RuntimeError as exc:
            return jsonify(error=str(exc)), 502

    @admin.get("/api/instances")
    def instances():
        return jsonify(instances=find_instances((phone_port, admin_port)), self_pid=os.getpid())

    @admin.post("/api/instances/kill")
    def instances_kill():
        body = data()
        if not isinstance(body, dict):
            return jsonify(error="Invalid request."), 400
        ports = (phone_port, admin_port)
        if body.get("all") is True:
            pids = [i["pid"] for i in find_instances(ports)]
        else:
            pids = body.get("pids")
            if not isinstance(pids, list) or not pids or len(pids) > 50 or not all(isinstance(p, int) and not isinstance(p, bool) for p in pids):
                return jsonify(error="Invalid request."), 400
        killed, refused = kill_instances(pids, ports)
        return jsonify(ok=not refused, killed=killed, refused=refused)

    @admin.post("/api/screen")
    def screen():
        body = data()
        if not isinstance(body, dict):
            return jsonify(error="Invalid request."), 400
        serial = body.get("serial")
        if serial is None:
            with hub.lock:
                hub.screen_serial = None
            return jsonify(ok=True)
        try:
            hub.validate_serial(serial)
        except RuntimeError as exc:
            return jsonify(error=str(exc)), 400
        with hub.lock:
            hub.screen_serial = serial
        return jsonify(ok=True)

    @admin.get("/api/frame")
    def frame():
        with hub.capture_lock:
            with hub.lock:
                serial = hub.screen_serial
            if not serial:
                return jsonify(error="Screen preview is stopped."), 409
            try:
                png = hub.command(["-s", serial, "exec-out", "screencap", "-p"], timeout=8)
                if not png.startswith(b"\x89PNG\r\n\x1a\n") or len(png) > 30_000_000:
                    raise RuntimeError("Device did not return a valid PNG screen capture.")
                with hub.lock:
                    if hub.screen_serial != serial:
                        return jsonify(error="Preview stopped or changed."), 409
                return make_response(png, 200, {"Content-Type": "image/png"})
            except RuntimeError as exc:
                return jsonify(error=str(exc)), 503

    return phone, admin


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--usb-only", action="store_true", help="Bind phone page to loopback only (requires ADB reverse)")
    parser.add_argument("--phone-port", type=int, default=8080)
    parser.add_argument("--admin-port", type=int, default=8081)
    parser.add_argument("--adb-path", help="Explicit path to adb executable")
    parser.add_argument("--scrcpy-path", help="Explicit path to scrcpy executable (live mirroring)")
    parser.add_argument("--kill-existing", action="store_true", help="Stop other running LocalLink copies before starting")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if not (1024 <= args.phone_port <= 65535 and 1024 <= args.admin_port <= 65535 and args.phone_port != args.admin_port):
        parser.error("Use two distinct ports between 1024 and 65535.")
    try:
        hub = Hub(find_adb(args.adb_path), find_scrcpy(args.scrcpy_path))
    except ValueError as exc:
        parser.error(str(exc))
    killed, busy, others = claim_ports((args.phone_port, args.admin_port), args.kill_existing)
    if killed:
        print("Stopped other LocalLink copies: " + ", ".join(map(str, killed)), flush=True)
    if busy:
        who = ", ".join(f"PID {i['pid']}" for i in others) or "another program (not LocalLink, so it was left alone)"
        parser.error("Port(s) " + ", ".join(map(str, busy)) + " already in use by " + who
                     + (". Close it, or start again with --kill-existing." if others else ". Choose different ports with --phone-port/--admin-port."))
    if others:
        print("Warning: other LocalLink copies are running: " + ", ".join(f"PID {i['pid']}" for i in others), flush=True)
    phone, admin = apps(hub, args.phone_port, args.admin_port, args.usb_only)
    admin_server = make_server("127.0.0.1", args.admin_port, admin, threaded=True)
    phone_server = make_server("127.0.0.1" if args.usb_only else "0.0.0.0", args.phone_port, phone, threaded=True)
    admin_url = f"http://127.0.0.1:{args.admin_port}"
    print("\nLocalLink is running.", flush=True)
    print("PC dashboard:", admin_url, flush=True)
    for ip in ([] if args.usb_only else lan_ips()):
        print(f"Phone via Wi-Fi: http://{ip}:{args.phone_port}", flush=True)
    print(f"Phone via ADB reverse: http://127.0.0.1:{args.phone_port}", flush=True)
    print("Press Ctrl+C to stop. Sessions are kept in memory only.", flush=True)
    thread = threading.Thread(target=phone_server.serve_forever, daemon=True)
    thread.start()
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(admin_url)).start()
    try:
        admin_server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        hub.stop_mirrors()
        phone_server.shutdown()
        phone_server.server_close()
        admin_server.server_close()


if __name__ == "__main__":
    main()
