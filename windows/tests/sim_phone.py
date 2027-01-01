"""Simulated Lynvia phone protocol test.
TCP control runs over real loopback sockets against the headless host process.
UDP is blocked by this VM's sandbox (sendto -> EPERM, verified), so UDP
discovery/mic/input/speaker are exercised in-process through the exact handler
methods the UDP loops call, with a capturing fake socket for speaker packets.
That limitation is labelled in the output, not hidden."""
import json, math, os, socket, struct, subprocess, sys, tempfile, time
from array import array

results = []
def check(name, ok, detail=""):
    results.append(bool(ok))
    print("%s %s %s" % ("PASS" if ok else "FAIL", name, detail))

def tcp_part(data_dir, app):
    proc = subprocess.Popen([sys.executable, app, "--headless", "--data-dir", data_dir],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        time.sleep(2.0)
        check("host process alive", proc.poll() is None)
        code = None
        with open(os.path.join(data_dir, "lynvia.log")) as f:
            for line in f:
                if "pair code" in line:
                    code = line.strip().split()[-1]
        check("pair code issued (6 digits)", bool(code and len(code) == 6), code or "")
        my_id = "sim-phone-0001"
        tcp = socket.create_connection(("127.0.0.1", 47811), timeout=5)
        f = tcp.makefile("r", encoding="utf-8")
        def send(o): tcp.sendall((json.dumps(o) + "\n").encode())
        def recv():
            line = f.readline()
            return json.loads(line) if line else {}
        send({"t": "pair", "code": "000000" if code != "000000" else "111111",
              "id": my_id, "name": "Sim Phone"})
        check("wrong pair code rejected", recv().get("t") == "pair_fail")
        send({"t": "pair", "code": code, "id": my_id, "name": "Sim Phone",
              "ips": ["192.168.1.9", "100.64.1.99"]})
        paired = recv()
        check("pairing succeeds + token issued",
              paired.get("t") == "paired" and bool(paired.get("token")),
              str(paired)[:90])
        check("paired reply carries host id + ordered ips (v1.1)",
              bool(paired.get("id")) and isinstance(paired.get("ips"), list)
              and len(paired["ips"]) >= 1, str(paired)[:160])
        state = recv()
        check("state pushed after pair (mic/speaker/touchpad on)",
              state.get("t") == "state" and state.get("mic") is True
              and state.get("speaker") is True and state.get("touchpad") is True,
              str(state)[:140])
        send({"t": "state", "muted": True, "volume": 0.5})
        send({"t": "heartbeat", "ts": int(time.time() * 1000)})
        got_hb, got_level = False, False
        tcp.settimeout(4)
        for _ in range(40):
            m = recv()
            got_hb |= m.get("t") == "heartbeat"
            got_level |= m.get("t") == "level"
            if got_hb and got_level:
                break
        check("heartbeat reply", got_hb)
        check("level messages flowing (10 Hz)", got_level)
        send({"t": "bye"}); tcp.close(); time.sleep(0.5)
        tcp2 = socket.create_connection(("127.0.0.1", 47811), timeout=5)
        f2 = tcp2.makefile("r", encoding="utf-8")
        tcp2.sendall((json.dumps({"t": "hello", "id": my_id,
                                   "token": paired["token"],
                                   "name": "Sim Phone",
                                   "ips": ["192.168.1.9", "100.64.1.99"]})
                      + "\n").encode())
        welcome = json.loads(f2.readline())
        check("hello/welcome auto-reconnect (no code)",
              welcome.get("t") == "welcome" and "state" in welcome,
              str(welcome)[:110])
        check("welcome carries same host id + ips (v1.1)",
              welcome.get("id") == paired.get("id")
              and welcome.get("ips") == paired.get("ips"),
              str(welcome)[:160])
        check("state from phone persisted (muted+volume in welcome)",
              welcome["state"].get("muted") is True
              and abs(welcome["state"].get("volume", 0) - 0.5) < 0.01)
        tcp2.close(); time.sleep(0.5)
        with open(os.path.join(data_dir, "lynvia.log")) as fh:
            log = fh.read()
        check("host log: paired + welcome recorded",
              "paired Sim Galaxy" in log and "welcome Sim Galaxy" in log)
        print("--- host log tail ---")
        print("\n".join(log.strip().splitlines()[-6:]))
    finally:
        proc.terminate()
        try: proc.wait(timeout=5)
        except subprocess.TimeoutExpired: proc.kill()

class FakeSock:
    def __init__(self): self.sent = []
    def sendto(self, data, addr): self.sent.append((data, addr))

def udp_handlers_part(app_dir):
    sys.path.insert(0, app_dir)
    from lynvia_core import Host
    from lynvia_input import InputApplier
    applier = InputApplier()
    h = Host(data_dir=tempfile.mkdtemp(prefix="lynvia-udp-"), input_applier=applier)
    payload = h.announce_payload()
    check("discovery announce payload shape",
          payload["app"] == "lynvia" and payload["type"] == "pc"
          and payload["tcp"] == 47811, str(payload)[:120])
    h.handle_discovery({"app": "lynvia", "v": 1, "id": "sim-phone-0001",
                        "name": "Sim Phone", "type": "phone",
                        "ip": "127.0.0.1", "tcp": 47811, "battery": 82,
                        "paired": True, "ts": int(time.time() * 1000)},
                       ("127.0.0.1", 47810))
    devs = h.nearby_devices()
    check("nearby list shows phone (name/IP/battery/online)",
          len(devs) == 1 and devs[0]["online"] and devs[0]["battery"] == 82,
          str(devs)[:140])
    h.devices["sim-phone-0001"]["last_seen"] = time.time() - 10
    check("unpaired/expired device leaves list after 4s",
          h.nearby_devices() == [] or
          all(not d["online"] for d in h.nearby_devices()))
    pong = h.handle_input({"t": "ping", "ts": 12345}, ("127.0.0.1", 47814))
    check("ping -> pong", pong == {"t": "pong", "ts": 12345}, str(pong))
    h.session = {"id": "sim-phone-0001", "name": "Sim", "ip": "127.0.0.1",
                 "sock": FakeSock(), "connected_at": time.time(),
                 "last_hb": time.time()}
    # mic frames -> level + jitter buffer
    for seq in range(1, 31):
        a = array("h", [int(12000 * math.sin(2 * math.pi * 440 * i / 48000))
                        for i in range(480)])
        header = b"LY" + bytes([1, 0]) + struct.pack(
            ">II", seq, int(time.time() * 1000) & 0xFFFFFFFF)
        h.handle_mic(header + a.tobytes(), ("127.0.0.1", 47812))
    check("mic UDP frames received + RMS level", h.mic_frames == 30
          and h.mic_level > 0.1, "frames=%d level=%.3f" % (h.mic_frames, h.mic_level))
    pulled = h.pull_mic_pcm(960)
    check("jitter buffer pull returns PCM", len(pulled) == 960 and any(pulled))
    h.state["muted"] = True
    a = array("h", [12000] * 480)
    header = b"LY" + bytes([1, 0]) + struct.pack(">II", 31, 0)
    h.handle_mic(header + a.tobytes(), ("127.0.0.1", 47812))
    check("muted mic level honestly zero", h.mic_level == 0.0)
    h.state["muted"] = False
    # input events parsed + applied (recorded; SendInput is Windows-only)
    for ev in ({"t": "move", "dx": 12.5, "dy": -4.0},
               {"t": "click", "button": "left", "action": "click"},
               {"t": "scroll", "dy": 2.0, "dx": 0.0},
               {"t": "key", "text": "Hello Lynvia"},
               {"t": "keycode", "code": "ENTER", "mod": ["ctrl"]},
               {"t": "keycode", "code": "L", "mod": ["win"]},
               {"t": "media", "action": "play_pause"}):
        h.handle_input(ev, ("127.0.0.1", 47814))
    check("input events applied in order (incl. Win+L letter keycode)", h.input_events == 7
          and applier.applied[0].startswith("move")
          and "Hello Lynvia" in applier.applied[3], str(applier.applied))
    h.handle_input({"t": "move", "dx": 5, "dy": 5}, ("10.0.0.99", 47814))
    check("input from non-session IP rejected", h.input_events == 7)
    # speaker packetizer with synthetic PCM (labelled: no WASAPI on Linux)
    fake = FakeSock(); h._spk_sock = fake
    stereo = array("h", [8000, -8000] * 4800).tobytes()
    sent = h.send_speaker_pcm(stereo)
    ok = all(d[:2] == b"LY" and d[2] == 2 and len(d) == 12 + 1920
             for d, _ in fake.sent)
    check("speaker packetizer (synthetic PCM)", sent == 10 and len(fake.sent) == 10
          and ok, "sent=%d" % sent)
    check("speaker RMS level computed", h.spk_level > 0.2, "%.3f" % h.spk_level)
    check("pair URI shape", h.pair_uri().startswith("lynvia://pair?ip=")
          and "code=" in h.pair_uri(), h.pair_uri())
    # Full duplex (v1.0.2): mic in + speaker out at the same time, and a
    # blocked speaker send must not stall the mic path (separate locks).
    import threading
    h.state["muted"] = False
    release = threading.Event()
    class SlowSock:
        def __init__(self): self.sent = []
        def sendto(self, data, addr):
            release.wait(5)
            self.sent.append((data, addr))
    slow = SlowSock(); h._spk_sock = slow
    spk_thread = threading.Thread(
        target=lambda: h.send_speaker_pcm(
            array("h", [8000, -8000] * 4800).tobytes()), daemon=True)
    spk_thread.start()
    time.sleep(0.2)     # speaker thread now blocked inside sendto
    t0 = time.time()
    for seq in range(100, 130):
        a = array("h", [9000] * 480)
        header = b"LY" + bytes([1, 0]) + struct.pack(">II", seq, 0)
        h.handle_mic(header + a.tobytes(), ("127.0.0.1", 47812))
    pulled = h.pull_mic_pcm(960)
    mic_dt = time.time() - t0
    check("full duplex: mic path not stalled by blocked speaker send",
          mic_dt < 1.0 and len(pulled) == 960 and any(pulled),
          "mic_dt=%.3fs" % mic_dt)
    release.set(); spk_thread.join(5)
    check("full duplex: speaker frames still delivered after unblock",
          len(slow.sent) == 10, "sent=%d" % len(slow.sent))


IPCONFIG_SAMPLE = """
Windows IP Configuration


Ethernet adapter Ethernet 2:

   Connection-specific DNS Suffix  . :
   IPv4 Address. . . . . . . . . . . : 192.168.56.1
   Subnet Mask . . . . . . . . . . . : 255.255.255.0
   Default Gateway . . . . . . . . . :

Ethernet adapter Tailscale:

   IPv4 Address. . . . . . . . . . . : 100.64.1.20
   Subnet Mask . . . . . . . . . . . : 255.192.0.0

Ethernet adapter Ethernet:

   Connection-specific DNS Suffix  . : lan
   IPv4 Address. . . . . . . . . . . : 192.168.1.10
   Subnet Mask . . . . . . . . . . . : 255.255.255.0
   Default Gateway . . . . . . . . . : 192.168.1.1

Ethernet adapter OpenVPN TAP-Windows6:

   Media State . . . . . . . . . . . : Media disconnected
   Connection-specific DNS Suffix  . :
"""

def multiaddr_part(app_dir):
    sys.path.insert(0, app_dir)
    from lynvia_core import (Host, classify_ip, order_ips, order_candidates,
                             parse_ipconfig, via_label, VERSION)
    check("version 1.0.3", VERSION == "1.0.3", VERSION)
    bounds = [("192.168.1.5", "lan"), ("10.0.0.2", "lan"),
              ("172.16.0.2", "lan"), ("172.31.255.2", "lan"),
              ("172.15.0.2", "other"), ("172.32.0.2", "other"),
              ("100.64.0.2", "tailscale"), ("100.64.1.20", "tailscale"),
              ("100.127.0.2", "tailscale"), ("100.63.0.2", "other"),
              ("100.128.0.2", "other"), ("8.8.8.8", "other")]
    check("IP classification boundaries",
          all(classify_ip(ip) == c for ip, c in bounds), str(bounds))
    check("via labels", via_label("192.168.1.5") == "LAN"
          and via_label("100.64.1.20") == "Tailscale"
          and via_label("8.8.8.8") == "")
    check("order_ips: LAN < Tailscale < other, stable, deduped",
          order_ips(["8.8.8.8", "100.64.1.20", "192.168.1.9",
                     "192.168.1.5", "100.64.1.20", "127.0.0.1"])
          == ["192.168.1.9", "192.168.1.5", "100.64.1.20", "8.8.8.8"])
    check("order_ips heuristic: VirtualBox 192.168.56.x never primary",
          order_ips(["192.168.56.1", "100.64.1.20", "192.168.1.5"])
          == ["192.168.1.5", "100.64.1.20", "192.168.56.1"])
    pairs = parse_ipconfig(IPCONFIG_SAMPLE)
    check("ipconfig parse: names + gateway, disconnected TAP omitted",
          pairs == [("Ethernet 2", "192.168.56.1", ""),
                    ("Tailscale", "100.64.1.20", ""),
                    ("Ethernet", "192.168.1.10", "192.168.1.1")],
          str(pairs))
    # Exact real-device fixture (the developer's PC, 2027-01-01): VirtualBox
    # host-only with no gateway was announced by v1.0.0; the gateway-
    # bearing Ethernet must win.
    real_pc = [("Ethernet 2", "192.168.56.1", ""),
               ("Ethernet", "192.168.1.10", "192.168.1.1"),
               ("Tailscale", "100.64.1.20", ""),
               ("OpenVPN TAP-Windows6", "10.8.0.2", "10.8.0.1")]
    real_ordered = [c["ip"] for c in order_candidates(real_pc)]
    check("real PC fixture: primary is 192.168.1.10 (gateway LAN)",
          real_ordered[0] == "192.168.1.10"
          and real_ordered[1] == "100.64.1.20"
          and real_ordered[-1] == "10.8.0.2", str(real_ordered))
    check("gateway-less LAN drops below Tailscale, gateway LAN above",
          [c["ip"] for c in order_candidates(
              [("Ethernet 2", "192.168.10.1", ""),
               ("Tailscale", "100.64.1.20", ""),
               ("Wi-Fi", "192.168.1.10", "192.168.1.1")])]
          == ["192.168.1.10", "100.64.1.20", "192.168.10.1"])
    fake = [("VirtualBox Host-Only Network", "192.168.56.1"),
            ("Tailscale", "100.64.1.20"),
            ("VMware Network Adapter VMnet8", "192.168.174.1"),
            ("vEthernet (WSL)", "172.24.0.1"),
            ("Wi-Fi", "192.168.1.5", "192.168.1.1"),
            ("Ethernet", "169.254.10.2")]
    ordered = [c["ip"] for c in order_candidates(fake)]
    check("adapter ordering: real LAN first, Tailscale fallback, virtual/APIPA last",
          ordered == ["192.168.1.5", "100.64.1.20", "192.168.56.1",
                      "192.168.174.1", "172.24.0.1", "169.254.10.2"],
          str(ordered))
    h = Host(data_dir=tempfile.mkdtemp(prefix="lynvia-multi-"))
    h.candidates = lambda: order_candidates(fake)
    check("primary_ip is real LAN, not VirtualBox/Tailscale",
          h.primary_ip() == "192.168.1.5", h.primary_ip())
    payload = h.announce_payload()
    check("announce ip=first candidate + ips ordered",
          payload["ip"] == "192.168.1.5" and payload["ips"] == ordered,
          str(payload)[:180])
    uri = h.pair_uri()
    check("QR pair URI carries ip + ips list",
          uri.startswith("lynvia://pair?ip=192.168.1.5&ips=192.168.1.5,")
          and "100.64.1.20" in uri and "&port=47811&code=" in uri, uri)
    check("broadcast egresses real LAN interface only",
          h.broadcast_interfaces() == ["192.168.1.5"],
          str(h.broadcast_interfaces()))
    plan = h.announce_plan()
    check("announce plan: broadcast bound to LAN IP, no virtual subnet bcast",
          ("255.255.255.255", "192.168.1.5") in plan
          and ("192.168.1.255", "192.168.1.5") in plan
          and all(d not in ("192.168.56.255", "100.64.1.255")
                  for d, _ in plan), str(plan))
    # paired phone known on LAN + Tailscale: unicast announce targets
    h.settings["paired"]["phone-1"] = {
        "token": "t", "name": "Phone", "ip": "100.64.1.99",
        "ips": ["192.168.1.9", "100.64.1.99"], "last_seen": time.time()}
    targets = h.paired_unicast_targets()
    check("unicast announce targets = paired phone candidates",
          targets == ["192.168.1.9", "100.64.1.99"], str(targets))
    plan = h.announce_plan()
    check("announce plan includes unicast to paired phone (Tailscale path)",
          ("100.64.1.99", None) in plan and ("192.168.1.9", None) in plan,
          str(plan))
    # device entry: announce arrives via Tailscale, display stays LAN
    h.handle_discovery({"app": "lynvia", "v": 1, "id": "phone-1",
                        "name": "Android Phone", "type": "phone",
                        "ip": "192.168.1.9",
                        "ips": ["192.168.1.9", "100.64.1.99"],
                        "tcp": 47811, "battery": 70, "paired": True,
                        "ts": int(time.time() * 1000)},
                       ("100.64.1.99", 47810))
    dev = h.nearby_devices()[0]
    check("device entry stores ips, LAN display IP, honest via=Tailscale",
          dev["ips"] == ["192.168.1.9", "100.64.1.99"]
          and dev["ip"] == "192.168.1.9" and dev["via"] == "Tailscale",
          str(dev)[:200])
    check("ping targets cover every candidate",
          h.ping_targets() == ["192.168.1.9", "100.64.1.99"],
          str(h.ping_targets()))
    h.handle_input({"t": "pong", "ts": int(time.time() * 1000) - 12},
                   ("192.168.1.9", 47814))
    dev = h.nearby_devices()[0]
    check("pong updates latency + best_ip/via to proven LAN path",
          dev["latency"] is not None and dev["best_ip"] == "192.168.1.9"
          and dev["via"] == "LAN", str(dev)[:200])
    fake_sock = FakeSock()
    h.request_connect(dev, sock=fake_sock)
    sent_to = [addr[0] for _, addr in fake_sock.sent]
    msg = json.loads(fake_sock.sent[0][0].decode())
    check("connect_request to every candidate, carries host ips",
          sent_to == ["192.168.1.9", "100.64.1.99"]
          and msg["ip"] == "192.168.1.5" and msg["ips"] == ordered,
          str(sent_to) + " " + str(msg)[:120])
    snap = h.snapshot()
    check("snapshot exposes ips + adapters for UI",
          snap["ips"] == ordered and snap["adapters"][0]["name"] == "Wi-Fi"
          and snap["ip"] == "192.168.1.5", str(snap["ips"]))
    # full session over a Tailscale source IP: mic in, speaker out, input
    h.session = {"id": "phone-1", "name": "Android Phone", "ip": "100.64.1.99",
                 "sock": FakeSock(), "connected_at": time.time(),
                 "last_hb": time.time()}
    a = array("h", [12000] * 480)
    header = b"LY" + bytes([1, 0]) + struct.pack(">II", 1, 0)
    h.handle_mic(header + a.tobytes(), ("100.64.1.99", 47812))
    check("mic accepted from Tailscale session IP", h.mic_frames == 1)
    spk = FakeSock(); h._spk_sock = spk
    h.send_speaker_pcm(array("h", [8000, -8000] * 480).tobytes())
    check("speaker packets go to Tailscale session IP",
          len(spk.sent) == 1 and spk.sent[0][1] == ("100.64.1.99", 47813),
          str([addr for _, addr in spk.sent]))
    before = h.input_events
    h.handle_input({"t": "move", "dx": 1, "dy": 1}, ("100.64.1.99", 47814))
    check("input accepted from Tailscale session IP",
          h.input_events == before + 1)
    pong_sock = FakeSock()
    h.handle_input({"t": "ping", "ts": 777}, ("100.64.1.99", 47814),
                   reply_sock=pong_sock)
    check("ping reply goes to sender (Tailscale)",
          pong_sock.sent and pong_sock.sent[0][1] == ("100.64.1.99", 47814)
          and json.loads(pong_sock.sent[0][0].decode())["ts"] == 777)

def static_part():
    here = os.path.dirname(os.path.abspath(__file__))
    win = os.path.join(here, "..")
    nsi = open(os.path.join(win, "installer.nsi")).read()
    check("installer firewall profile=any (no private,domain)",
          nsi.count("profile=any") >= 3 and "private,domain" not in nsi)
    check("installer ports incl. UDP 47813 + version 1.0.3",
          "47810,47812,47813,47814" in nsi and "47811" in nsi
          and '"1.0.3"' in nsi)
    check("installer never touches %APPDATA% settings (upgrade-safe)",
          "APPDATA" not in nsi.replace("%APPDATA%\\Lynvia settings", "")
          .replace("%APPDATA%\\Lynvia and are never touched", "")
          .replace("settings live in %APPDATA%\\Lynvia", ""))
    build = open(os.path.join(win, "build.py")).read()
    check("build.py outputs v1.0.3 installers",
          'VERSION = "1.0.3"' in build and "Lynvia-Setup-v%s" in build)
    core = open(os.path.join(win, "src", "app", "lynvia_core.py")).read()
    check('all listen sockets bind "" (all interfaces)',
          core.count('bind(("",') >= 2)

def main():
    here = os.path.dirname(os.path.abspath(__file__))
    app = os.path.join(here, "..", "src", "app", "main.pyw")
    print("== TCP control over real loopback ==")
    tcp_part(tempfile.mkdtemp(prefix="lynvia-tcp-"), app)
    print("== UDP handlers in-process (VM blocks UDP sendto: EPERM) ==")
    udp_handlers_part(os.path.join(here, "..", "src", "app"))
    print("== v1.1 multi-address (LAN/Tailscale/VirtualBox) ==")
    multiaddr_part(os.path.join(here, "..", "src", "app"))
    print("== installer/build static checks ==")
    static_part()
    print("RESULT: %d/%d passed" % (sum(results), len(results)))
    return 0 if all(results) else 1

if __name__ == "__main__":
    sys.exit(main())
