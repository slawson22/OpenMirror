import subprocess
import unittest
from unittest.mock import patch
from app import Hub, apps


class FakeProc:
    """Stands in for a scrcpy process. exit_code None means it keeps running."""
    launched = []

    def __init__(self, cmd, exit_code=None, output=b"", **kwargs):
        self.cmd, self.kwargs, self.exit_code, self.terminated = cmd, kwargs, exit_code, False
        if output:
            kwargs["stdout"].write(output)
        FakeProc.launched.append(self)

    def wait(self, timeout=None):
        if self.exit_code is None:
            raise subprocess.TimeoutExpired(self.cmd, timeout)
        return self.exit_code

    def poll(self):
        return self.exit_code if not self.terminated else 0

    def terminate(self):
        self.terminated = True


class FakeHub(Hub):
    def __init__(self):
        super().__init__("fake-adb", "fake-scrcpy")
        self.captures = 0
        self.calls = []

    def command(self, args, timeout=10):
        if args == ["devices", "-l"]:
            return b"List of devices attached\nABC123 device product:demo model:Demo_Phone\nOTHER unauthorized\n"
        if args == ["-s", "ABC123", "exec-out", "screencap", "-p"]:
            self.captures += 1
            return b"\x89PNG\r\n\x1a\nFAKE-TEST-IMAGE"
        if args[0] == "pair":
            self.calls.append(args)
            if args[2] == "000000":
                return b"error: protocol fault (couldn't read status message): Success\n"
            return b"Successfully paired to " + args[1].encode() + b" [guid=adb-TEST]\n"
        if args[0] == "connect":
            self.calls.append(args)
            if args[1].endswith(":40404"):
                return b"failed to connect to '" + args[1].encode() + b"': Connection refused\n"
            return b"connected to " + args[1].encode() + b"\n"
        raise RuntimeError("Unexpected test command")


class LocalLinkTests(unittest.TestCase):
    def setUp(self):
        self.hub = FakeHub()
        phone, admin = apps(self.hub)
        self.p = phone.test_client()
        self.a = admin.test_client()
        self.ph = {"X-LocalLink": "1"}
        self.ah = {"X-Admin-Key": self.hub.csrf}
        self.ab = "http://127.0.0.1:8081"
        self.pb = "http://127.0.0.1:8080"

    def pget(self, path):
        return self.p.get(path, base_url=self.pb)

    def ppost(self, path, body):
        return self.p.post(path, json=body, headers=self.ph, base_url=self.pb)

    def aget(self, path):
        return self.a.get(path, headers=self.ah, base_url=self.ab)

    def apost(self, path, body):
        return self.a.post(path, json=body, headers=self.ah, base_url=self.ab)

    def pair(self):
        return self.ppost("/api/pair", {"name":"My Phone","pin":self.hub.pin})

    def test_ui_routes(self):
        self.assertIn(b"Pair with your PC", self.pget("/").data)
        self.assertIn(b"Android screen preview", self.aget("/").data)

    def test_connection_qr_local_png(self):
        with patch("app.lan_ips", return_value=["192.168.1.50"]):
            dashboard = self.aget("/")
            self.assertIn(b"/qr/192.168.1.50", dashboard.data)
            self.assertIn(b"192.168.1.50:8080", dashboard.data)
            with patch("app.qrcode.make", wraps=__import__("qrcode").make) as make:
                result = self.aget("/qr/192.168.1.50")
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.content_type, "image/png")
                self.assertTrue(result.data.startswith(b"\x89PNG\r\n\x1a\n"))
                self.assertEqual(make.call_args.args, ("http://192.168.1.50:8080",))
            self.assertEqual(self.aget("/qr/192.168.1.51").status_code, 404)
            self.assertEqual(self.pget("/qr/192.168.1.50").status_code, 404)

    def test_qr_usb_only_and_custom_port(self):
        with patch("app.lan_ips", return_value=["192.168.1.50"]):
            _, admin = apps(self.hub, phone_port=18080, usb_only=True)
            client = admin.test_client()
            page = client.get("/", base_url=self.ab)
            self.assertIn(b"/qr/127.0.0.1", page.data)
            self.assertNotIn(b"192.168.1.50", page.data)
            with patch("app.qrcode.make", wraps=__import__("qrcode").make) as make:
                result = client.get("/qr/127.0.0.1", base_url=self.ab)
                self.assertEqual(result.status_code, 200)
                self.assertEqual(make.call_args.args, ("http://127.0.0.1:18080",))
            self.assertEqual(client.get("/qr/192.168.1.50", base_url=self.ab).status_code, 404)

    def test_qr_restricted_to_pc_dashboard(self):
        self.assertEqual(self.a.get("/qr/127.0.0.1", base_url=self.ab,
                                    environ_overrides={"REMOTE_ADDR":"192.168.1.30"}).status_code, 403)
        self.assertEqual(self.a.get("/qr/127.0.0.1", base_url="http://evil.example:8081").status_code, 403)

    def test_full_pairing_cycle(self):
        self.assertEqual(self.pget("/api/status").json["status"], "unpaired")
        self.assertEqual(self.ppost("/api/pair", {"pin":"wrong"}).status_code,403)
        self.assertEqual(self.pair().json["status"], "pending")
        self.assertEqual(self.ppost("/api/ping",{}).status_code,403)
        item = self.aget("/api/state").json["devices"][0]
        self.assertEqual(self.apost("/api/device",{"id":item["id"],"action":"approve"}).status_code,200)
        self.assertEqual(self.pget("/api/status").json["status"],"approved")
        self.assertEqual(self.ppost("/api/ping",{}).json["pings"],1)
        self.assertEqual(self.aget("/api/state").json["devices"][0]["pings"],1)
        self.assertEqual(self.apost("/api/device",{"id":item["id"],"action":"disconnect"}).status_code,200)
        self.assertEqual(self.pget("/api/status").json["status"],"unpaired")

    def test_rotate_cancels_pending(self):
        self.pair()
        self.apost("/api/rotate",{})
        self.assertEqual(self.pget("/api/status").json["status"],"unpaired")

    def test_phone_disconnect(self):
        self.pair()
        self.ppost("/api/disconnect",{})
        self.assertEqual(self.aget("/api/state").json["devices"],[])

    def test_admin_api_key_required(self):
        self.assertEqual(self.a.get("/api/state",base_url=self.ab).status_code,403)

    def test_admin_rejects_lan_and_dns_rebinding(self):
        self.assertEqual(self.a.get("/",base_url=self.ab,environ_overrides={"REMOTE_ADDR":"192.168.1.30"}).status_code,403)
        self.assertEqual(self.a.get("/",base_url="http://evil.example:8081").status_code,403)

    def test_phone_rejects_public_ip_and_cross_origin(self):
        self.assertEqual(self.p.get("/",base_url=self.pb,environ_overrides={"REMOTE_ADDR":"8.8.8.8"}).status_code,403)
        self.assertEqual(self.p.post("/api/pair",json={"pin":self.hub.pin},base_url=self.pb).status_code,403)
        self.assertEqual(self.p.post("/api/pair",json={"pin":self.hub.pin},headers={"X-LocalLink":"1","Origin":"http://evil.example"},base_url=self.pb).status_code,403)

    def test_rate_limit(self):
        for _ in range(12):
            self.assertEqual(self.ppost("/api/pair",{"pin":"incorrect"}).status_code,403)
        self.assertEqual(self.pair().status_code,429)

    def test_adb_screen_capture_lifecycle(self):
        devices = self.aget("/api/adb").json["devices"]
        self.assertEqual(len(devices),2)
        self.assertEqual(self.aget("/api/frame").status_code,409)
        self.assertEqual(self.apost("/api/screen",{"serial":"OTHER"}).status_code,400)
        self.assertEqual(self.apost("/api/screen",{"serial":"ABC123"}).status_code,200)
        result = self.aget("/api/frame")
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.content_type,"image/png")
        self.assertEqual(self.hub.captures,1)
        self.apost("/api/screen",{"serial":None})
        self.assertEqual(self.aget("/api/frame").status_code,409)

    def test_wireless_pair_and_connect(self):
        r = self.apost("/api/adb/pair", {"endpoint": "192.168.1.20:37099", "code": "123456"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("Successfully paired", r.json["message"])
        r = self.apost("/api/adb/connect", {"endpoint": " 192.168.1.20:41233 "})
        self.assertEqual(r.status_code, 200)
        self.assertIn("connected to 192.168.1.20:41233", r.json["message"])
        self.assertEqual(self.hub.calls, [["pair", "192.168.1.20:37099", "123456"], ["connect", "192.168.1.20:41233"]])

    def test_wireless_rejects_bad_input(self):
        bad_endpoints = ["", "phone.local:5555", "8.8.8.8:5555", "192.168.1.20", "192.168.1.20:80",
                         "192.168.1.20:70000", "192.168.1.20:5555 -a", "-s 192.168.1.20:5555", None, 5]
        for endpoint in bad_endpoints:
            self.assertEqual(self.apost("/api/adb/connect", {"endpoint": endpoint}).status_code, 400, endpoint)
            self.assertEqual(self.apost("/api/adb/pair", {"endpoint": endpoint, "code": "123456"}).status_code, 400, endpoint)
        for code in ["", "12345", "1234567", "abcdef", "12 456"]:
            self.assertEqual(self.apost("/api/adb/pair", {"endpoint": "192.168.1.20:37099", "code": code}).status_code, 400, code)
        self.assertEqual(self.hub.calls, [])

    def test_wireless_reports_adb_failure(self):
        r = self.apost("/api/adb/pair", {"endpoint": "192.168.1.20:37099", "code": "000000"})
        self.assertEqual(r.status_code, 502)
        self.assertIn("protocol fault", r.json["error"])
        r = self.apost("/api/adb/connect", {"endpoint": "192.168.1.20:40404"})
        self.assertEqual(r.status_code, 502)
        self.assertIn("failed to connect", r.json["error"])

    def test_wireless_requires_admin_key_and_is_not_on_phone_app(self):
        body = {"endpoint": "192.168.1.20:37099", "code": "123456"}
        self.assertEqual(self.a.post("/api/adb/pair", json=body, base_url=self.ab).status_code, 403)
        self.assertEqual(self.ppost("/api/adb/pair", body).status_code, 404)
        self.assertEqual(self.ppost("/api/adb/connect", body).status_code, 404)
        self.assertEqual(self.hub.calls, [])

    def test_find_adb_checks_project_folder(self):
        from pathlib import Path
        import app
        with patch.object(app, "ROOT", Path(__file__).parent):
            self.assertTrue(app.find_adb().lower().endswith("adb.exe"))

    def test_lan_ips_puts_default_route_first(self):
        class FakeSocket:
            def __init__(self, *a): pass
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def connect(self, addr): pass
            def getsockname(self): return ("192.168.11.164", 1234)
        with patch("app.socket.gethostbyname_ex", return_value=("h", [], ["172.30.192.1", "192.168.11.164"])), \
             patch("app.socket.socket", FakeSocket):
            import app
            self.assertEqual(app.lan_ips(), ["192.168.11.164", "172.30.192.1"])

    def test_live_mirror_launches_scrcpy_once(self):
        FakeProc.launched = []
        with patch("app.subprocess.Popen", side_effect=lambda cmd, **kw: FakeProc(cmd, **kw)):
            r = self.apost("/api/mirror", {"serial": "ABC123"})
            self.assertEqual(r.status_code, 200)
            self.assertIn("opened", r.json["message"])
            proc = FakeProc.launched[0]
            self.assertEqual(proc.cmd[:3], ["fake-scrcpy", "-s", "ABC123"])
            self.assertNotIn("--no-control", proc.cmd)
            self.assertEqual(proc.kwargs["env"]["ADB"], "fake-adb")
            self.assertEqual(self.aget("/api/state").json["mirrors"], ["ABC123"])
            again = self.apost("/api/mirror", {"serial": "ABC123", "view_only": True})
            self.assertIn("already open", again.json["message"])
            self.assertEqual(len(FakeProc.launched), 1)
            self.hub.stop_mirrors()
            self.assertTrue(proc.terminated)
            self.assertEqual(self.aget("/api/state").json["mirrors"], [])

    def test_live_mirror_view_only_flag(self):
        FakeProc.launched = []
        with patch("app.subprocess.Popen", side_effect=lambda cmd, **kw: FakeProc(cmd, **kw)):
            self.assertEqual(self.apost("/api/mirror", {"serial": "ABC123", "view_only": True}).status_code, 200)
            self.assertIn("--no-control", FakeProc.launched[0].cmd)
            self.hub.stop_mirrors()

    def test_live_mirror_rejects_bad_requests(self):
        with patch("app.subprocess.Popen") as popen:
            self.assertEqual(self.apost("/api/mirror", {"serial": "OTHER"}).status_code, 502)
            self.assertEqual(self.apost("/api/mirror", {"serial": "NOPE"}).status_code, 502)
            self.assertEqual(self.apost("/api/mirror", {"serial": ["ABC123"]}).status_code, 502)
            self.assertEqual(self.apost("/api/mirror", {}).status_code, 502)
            self.assertEqual(self.apost("/api/mirror", {"serial": "ABC123", "view_only": "yes"}).status_code, 400)
            popen.assert_not_called()
        self.hub.scrcpy = None
        r = self.apost("/api/mirror", {"serial": "ABC123"})
        self.assertEqual(r.status_code, 502)
        self.assertIn("scrcpy was not found", r.json["error"])

    def test_live_mirror_reports_scrcpy_failure(self):
        with patch("app.subprocess.Popen", side_effect=lambda cmd, **kw: FakeProc(cmd, exit_code=1, output=b"ERROR: Device unauthorized", **kw)):
            r = self.apost("/api/mirror", {"serial": "ABC123"})
        self.assertEqual(r.status_code, 502)
        self.assertIn("Device unauthorized", r.json["error"])
        self.assertEqual(self.aget("/api/state").json["mirrors"], [])

    def test_live_mirror_admin_only(self):
        self.assertEqual(self.a.post("/api/mirror", json={"serial": "ABC123"}, base_url=self.ab).status_code, 403)
        self.assertEqual(self.ppost("/api/mirror", {"serial": "ABC123"}).status_code, 404)

    def test_find_scrcpy(self):
        import app
        with self.assertRaises(ValueError):
            app.find_scrcpy("C:/definitely/not/here/scrcpy.exe")
        with patch("app.shutil.which", return_value="C:/tools/scrcpy.exe"), patch.object(app, "ROOT", app.Path("C:/nonexistent-dir")):
            self.assertEqual(app.find_scrcpy(), "C:/tools/scrcpy.exe")

    def test_tools_found_in_homebrew_dirs_when_not_on_path(self):
        import app
        calls = []
        def fake_which(name, path=None):
            calls.append((name, path))
            return "/opt/homebrew/bin/" + name if path and "/opt/homebrew/bin" in path else None
        with patch("app.sys.platform", "darwin"), patch("app.shutil.which", fake_which), \
             patch.object(app, "ROOT", app.Path("C:/nonexistent-dir")):
            self.assertEqual(app.find_scrcpy(), "/opt/homebrew/bin/scrcpy")
            self.assertEqual(app.find_adb(), "/opt/homebrew/bin/adb")

    def test_scrcpy_install_hint_per_platform(self):
        import app
        with patch("app.sys.platform", "darwin"):
            self.assertIn("brew install scrcpy", app.scrcpy_install_hint())
        with patch("app.sys.platform", "win32"):
            self.assertIn("winget", app.scrcpy_install_hint())

    def test_mac_process_parsing_and_instance_detection(self):
        import app
        ps_out = (
            "    1     0 /sbin/launchd\n"
            "  501     1 /Applications/Safari.app/Contents/MacOS/Safari\n"
            " 4100   900 .venv/bin/python app.py\n"
            " 4200   900 /usr/bin/python3 /Users/other/app.py\n"
            "garbage line\n"
        )
        lsof_ports = "p4100\nn*:8080\nn127.0.0.1:8081\np501\nn[::1]:631\n"
        lsof_cwd = "p4100\nn" + str(app.ROOT) + "\np4200\nn/Users/other\n"
        procs = app.parse_ps(ps_out)
        self.assertEqual([p["pid"] for p in procs], [1, 501, 4100, 4200])
        self.assertEqual(app.parse_lsof_listeners(lsof_ports),
                         [{"port": 8080, "pid": 4100}, {"port": 8081, "pid": 4100}, {"port": 631, "pid": 501}])
        cwds = app.parse_lsof_cwd(lsof_cwd)
        for p in procs:
            p["exe"] = cwds.get(p["pid"], "")
        found = app.find_instances((8080, 8081), table=(procs, app.parse_lsof_listeners(lsof_ports)))
        self.assertEqual([i["pid"] for i in found], [4100])  # relative command line found via cwd; other app.py and Safari left alone
        self.assertEqual(found[0]["ports"], [8080, 8081])

    def fake_table(self):
        import os
        import app
        root = str(app.ROOT)
        def proc(pid, ppid, exe, cmd, started="2026-12-21T12:52:24"):
            return {"pid": pid, "ppid": ppid, "exe": exe, "cmd": cmd, "started": started}
        procs = [
            proc(100, 1, root + r"\.venv\Scripts\python.exe", '".venv\\Scripts\\python.exe"  app.py'),      # old launcher
            proc(101, 100, r"C:\Python\python.exe", '".venv\\Scripts\\python.exe"  app.py'),                # old child
            proc(200, 1, r"C:\Other\.venv\Scripts\python.exe", r"C:\Other\.venv\Scripts\python.exe C:\Other\app.py"),  # unrelated app.py
            proc(201, 1, r"C:\Python\python.exe", "python server.py"),                                     # unrelated
            proc(300, 1, root + r"\.venv\Scripts\python.exe", '".venv\\Scripts\\python.exe"  app.py'),      # our launcher
            proc(os.getpid(), 300, r"C:\Python\python.exe", '".venv\\Scripts\\python.exe"  app.py'),        # this process
        ]
        return procs, [{"port": 8080, "pid": 101}, {"port": 9999, "pid": 200}]

    def test_find_instances_excludes_self_and_unrelated(self):
        import app
        from unittest.mock import patch
        with patch("app.os.getppid", return_value=300):
            found = app.find_instances((8080, 8081), table=self.fake_table())
        self.assertEqual([i["pid"] for i in found], [100, 101])
        self.assertEqual(found[1]["ports"], [8080])

    def test_instances_api_search_and_kill(self):
        killed = []
        with patch("app.process_table", side_effect=lambda: self.fake_table()), patch("app.os.getppid", return_value=300), \
             patch("app.terminate", side_effect=lambda pid: killed.append(pid) or True):
            self.assertEqual([i["pid"] for i in self.aget("/api/instances").json["instances"]], [100, 101])
            r = self.apost("/api/instances/kill", {"pids": [101, 200, 201, 300, 999999]})
            self.assertEqual(r.json["killed"], [101])
            self.assertEqual(r.json["refused"], [200, 201, 300, 999999])
            self.assertEqual(killed, [101])
            killed.clear()
            self.assertEqual(self.apost("/api/instances/kill", {"all": True}).json["killed"], [100, 101])
            for bad in ({}, {"pids": []}, {"pids": ["101"]}, {"pids": [True]}, {"pids": 101}, {"pids": list(range(51))}):
                self.assertEqual(self.apost("/api/instances/kill", bad).status_code, 400, bad)

    def test_instances_admin_only(self):
        self.assertEqual(self.a.get("/api/instances", base_url=self.ab).status_code, 403)
        self.assertEqual(self.a.post("/api/instances/kill", json={"all": True}, base_url=self.ab).status_code, 403)
        self.assertEqual(self.pget("/api/instances").status_code, 404)
        self.assertEqual(self.ppost("/api/instances/kill", {"all": True}).status_code, 404)

    def test_claim_ports(self):
        import app
        others = [{"pid": 101, "parent": 100, "started": "", "ports": [8080], "command": "app.py"}]
        state = {"busy": True}
        def fake_kill(pids, ports=()):
            state["busy"] = False
            return list(pids), []
        with patch("app.find_instances", side_effect=lambda ports=(), table=None: others if state["busy"] else []), \
             patch("app.port_in_use", side_effect=lambda p: state["busy"]), patch("app.kill_instances", side_effect=fake_kill):
            self.assertEqual(app.claim_ports((8080, 8081), kill_existing=False), ([], [8080, 8081], others))
            self.assertEqual(app.claim_ports((8080, 8081), kill_existing=True), ([101], [], []))

    def test_claim_ports_leaves_foreign_listener_alone(self):
        import app
        with patch("app.find_instances", return_value=[]), patch("app.port_in_use", return_value=True), \
             patch("app.kill_instances") as kill:
            self.assertEqual(app.claim_ports((8080, 8081), kill_existing=True), ([], [8080, 8081], []))
            kill.assert_not_called()

    def test_phone_has_no_capture_api(self):
        self.assertEqual(self.pget("/api/frame").status_code,404)
        self.assertEqual(self.ppost("/api/screen",{"serial":"ABC123"}).status_code,404)


if __name__ == "__main__":
    unittest.main()
