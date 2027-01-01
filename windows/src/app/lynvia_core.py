"""Lynvia Windows host core: discovery, pairing, control, audio transport, input.
Implements ~/workspace/lynvia/protocol/PROTOCOL.md v1.1 exactly. No Qt here so
the core can run headless for protocol tests on any OS.

v1.1 (multi-address): every address the host can be reached on is advertised
as an ordered candidate list — LAN (RFC1918) first, then Tailscale
(100.64/10), then anything else — in discovery announces, the QR pair URI and
the paired/welcome replies, so a phone never dead-ends on an unreachable
Tailscale address while a LAN address exists (or vice versa). All sockets
bind "" (all interfaces); the session IP is the actual TCP source IP, so
mic/speaker/input/ping all follow whichever path the phone connected on."""
import json, math, os, platform, secrets, socket, struct, threading, time, uuid
from array import array
from collections import deque

VERSION = "1.0.3"
PORT_DISCOVERY, PORT_CONTROL, PORT_MIC, PORT_SPEAKER, PORT_INPUT = 47810, 47811, 47812, 47813, 47814
SAMPLE_RATE = 48000

def arch_label():
    return "64-bit" if struct.calcsize("P") == 8 else "32-bit"

def default_data_dir():
    env = os.environ.get("LYNVIA_DATA_DIR")
    if env:
        return env
    if os.name == "nt":
        return os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "Lynvia")
    return os.path.join(os.path.expanduser("~"), ".lynvia")

DEFAULT_SETTINGS = {
    "id": "", "pc_name": "", "paired": {},          # id -> {token,name,last_seen}
    "mic": True, "speaker": True, "touchpad": True, "muted": False,
    "speaker_muted": False,  # v1.0.3: icon-click mute, volume kept
    "gain_db": 6, "volume": 0.72, "sensitivity": 1.4, "mode": "low",
    "ptt_enabled": False, "noise_gate": True, "stereo": True,
    "keyboard_media": True, "scroll_classic": False,
    "start_with_windows": True, "minimise_to_tray": True, "close_to_tray": True,
    "auto_reconnect": True, "mic_route": "auto", "speaker_source": "auto",
    # Speaker monitor is explicit opt-in ONLY (v1.0.1): default off, and
    # monitor_optin_v101 records that the user toggled it in v1.0.1 itself.
    "monitor_speakers": False, "monitor_optin_v101": False,
}

def rms_level(pcm):
    if not pcm:
        return 0.0
    a = array("h"); a.frombytes(pcm[: len(pcm) // 2 * 2])
    if not a:
        return 0.0
    s = 0.0
    for v in a:
        s += v * v
    return min(1.0, math.sqrt(s / len(a)) / 32768.0)

def classify_ip(ip):
    """Protocol v1.1 address class: "lan" (RFC1918), "tailscale"
    (100.64/10 CGNAT range Tailscale assigns from) or "other"."""
    try:
        a, b = (int(p) for p in str(ip).split(".")[:2])
    except (ValueError, TypeError):
        return "other"
    if a == 10 or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168):
        return "lan"
    if a == 100 and 64 <= b <= 127:
        return "tailscale"
    return "other"

def via_label(ip):
    """Honest path label for the UI: "LAN", "Tailscale" or "" (unknown)."""
    return {"lan": "LAN", "tailscale": "Tailscale"}.get(classify_ip(ip), "")

# Virtual adapters a phone can never reach (host-only / NAT / WSL / Hyper-V
# switch networks). Real-device bug: the host announced its VirtualBox
# Host-Only 192.168.56.1 (and earlier its Tailscale 100.x) as the only
# address, so pairing dead-ended. Virtual addresses stay in the candidate
# list as a last resort but must never outrank a real Wi-Fi/Ethernet LAN.
_VIRTUAL_NAME_HINTS = ("virtualbox", "vmware", "hyper-v", "vethernet", "wsl",
                       "host-only", "docker", "virtual adapter",
                       "virtual ethernet", "loopback", "openvpn",
                       "tap-windows", "wintun", "wireguard")

def is_virtual_adapter(name, ip):
    n = (name or "").lower()
    if any(h in n for h in _VIRTUAL_NAME_HINTS):
        return True
    # IP heuristics when adapter names are unavailable: VirtualBox
    # Host-Only defaults to 192.168.56.0/24.
    return str(ip).startswith("192.168.56.")

def candidate_rank(ip, name="", gateway=None):
    """Ordering rank (lower = preferred):
      0 LAN with a default gateway   (the real Wi-Fi/Ethernet — confirmed
                                      on the developer's PC: Ethernet 192.168.1.10
                                      gw 192.168.1.1 beats Ethernet 2
                                      192.168.56.1 with no gateway)
      1 LAN, gateway unknown         (heuristic fallback path)
      2 Tailscale                    (reachable from the tailnet)
      3 other real address
      4 LAN known to have NO gateway (host-only / second NIC: a phone on
                                      the main network cannot reach it)
      5 virtual adapter (VirtualBox/VMware/Hyper-V/WSL/OpenVPN TAP/...)
      6 APIPA 169.254/16
    `gateway`: non-empty = present, "" = known absent, None = unknown."""
    ip = str(ip)
    if ip.startswith("169.254."):
        return 6
    if is_virtual_adapter(name, ip):
        return 5
    if classify_ip(ip) == "tailscale" or "tailscale" in (name or "").lower():
        return 2
    if classify_ip(ip) == "lan":
        if gateway:
            return 0
        return 4 if gateway == "" else 1
    return 3

def order_candidates(pairs):
    """[(adapter_name, ip[, gateway]), ...] -> ordered candidate dicts
    (stable within a rank, duplicates/loopback/unspecified dropped)."""
    seen, out = set(), []
    for pair in pairs or []:
        name, ip = pair[0], pair[1]
        gateway = pair[2] if len(pair) > 2 else None
        ip = str(ip).strip()
        if not ip or ip in seen or ip.startswith("127.") or ip == "0.0.0.0":
            continue
        seen.add(ip)
        out.append({"ip": ip, "name": name or "", "class": classify_ip(ip),
                    "virtual": is_virtual_adapter(name, ip),
                    "gateway": gateway,
                    "rank": candidate_rank(ip, name, gateway)})
    return sorted(out, key=lambda c: c["rank"])

def order_ips(ips, names=None):
    """Ordered candidate list: real LAN first, then Tailscale, then other,
    virtual adapters and APIPA last. Stable within each class; `names`
    optionally maps ip -> adapter name for virtual-adapter detection."""
    names = names or {}
    return [c["ip"] for c in order_candidates([(names.get(str(i).strip(), ""), i)
                                               for i in ips or []])]

def parse_ipconfig(text):
    """Parse `ipconfig` output into [(adapter_name, ipv4, gateway), ...]
    where gateway is the default-gateway value, "" when the adapter has
    none, and disconnected adapters (no IPv4) are omitted entirely.
    Adapter headers look like 'Wireless LAN adapter Wi-Fi:' or
    'Ethernet adapter VirtualBox Host-Only Network:'; address lines carry
    'IPv4' / 'Default Gateway' in every Windows locale we target."""
    import re
    pairs, adapter, ips, gateway = [], "", [], None
    def flush():
        for ip in ips:
            pairs.append((adapter, ip, gateway if gateway is not None else ""))
    for line in (text or "").splitlines():
        if line and not line[0].isspace() and line.rstrip().endswith(":"):
            flush(); ips, gateway = [], None
            adapter = line.rstrip()[:-1].strip()
            # 'Ethernet adapter X' / 'Wireless LAN adapter X' -> 'X'
            adapter = re.sub(r"^.*?\badapter\s+", "", adapter, flags=re.I)
            continue
        low = line.lower()
        if "ipv4" in low:
            m = re.search(r"(\d{1,3}(?:\.\d{1,3}){3})", line)
            if m:
                ips.append(m.group(1))
        elif "default gateway" in low:
            value = line.rsplit(":", 1)[-1].strip()
            m = re.search(r"(\d{1,3}(?:\.\d{1,3}){3})", value)
            gateway = m.group(1) if m else value   # "" = no gateway
    flush()
    return pairs

def _adapter_pairs():
    """(name, ip) for every local IPv4 address. Windows: ipconfig (fast,
    present on 32-bit too, names included). Elsewhere / on failure:
    route + hostname lookup with IP heuristics only."""
    pairs = []
    if os.name == "nt":
        try:
            import subprocess
            out = subprocess.run(
                ["ipconfig"], capture_output=True, timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            pairs = parse_ipconfig(out.stdout.decode("utf-8", "replace"))
        except Exception:
            pairs = []
    named = {pair[1] for pair in pairs}
    extra = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80)); extra.append(s.getsockname()[0]); s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            extra.append(info[4][0])
    except OSError:
        pass
    # The default-route address is a real interface: keep it ahead of
    # unnamed extras, but named adapter data wins for the same IP.
    for ip in extra:
        if ip not in named:
            pairs.append(("", ip, None)); named.add(ip)
    return pairs

_local_cache = {"at": 0.0, "cands": []}

def local_candidates(force=False):
    """Ordered local candidate dicts (see order_candidates). Cached briefly
    so one announce/QR/snapshot is self-consistent and the 200 ms UI
    refresh does not spawn ipconfig constantly."""
    now = time.time()
    if not force and now - _local_cache["at"] < 5.0 and _local_cache["cands"]:
        return [dict(c) for c in _local_cache["cands"]]
    cands = order_candidates(_adapter_pairs())
    _local_cache.update(at=now, cands=cands)
    return [dict(c) for c in cands]

def local_ipv4s(force=False):
    return [c["ip"] for c in local_candidates(force)]

def _device_ips(d):
    ips = set(d.get("ips") or [])
    for key in ("ip", "best_ip", "seen_ip"):
        if d.get(key):
            ips.add(d[key])
    return ips

def _same_device(a, b):
    """Stable identity first (device id); otherwise same name at an
    overlapping address. A phone that re-paired / reinstalled gets a
    new id, leaving a stale paired record for the same phone at the
    same IP — that pair must collapse into one row (v1.0.3: My Phone
    showed twice, connected + stale 'last seen' with a Forget button)."""
    if a.get("id") and a.get("id") == b.get("id"):
        return True
    name_a = (a.get("name") or "").strip().lower()
    name_b = (b.get("name") or "").strip().lower()
    return bool(name_a) and name_a == name_b and \
        bool(_device_ips(a) & _device_ips(b))

def dedupe_devices(devices):
    """One row per physical device. Connected wins over online wins
    over stale/paired-only; merged rows keep paired=True if any copy
    was paired, fill battery/latency from copies that have them, and
    carry every merged id in "ids" so Forget can remove all records.
    Pure function — unit-tested; used by Host.nearby_devices and
    defensively again by the UI."""
    ranked = sorted(devices or [],
                    key=lambda d: (bool(d.get("connected")),
                                   bool(d.get("online")),
                                   d.get("last_seen") or 0),
                    reverse=True)
    merged = []
    for d in ranked:
        hit = next((m for m in merged if _same_device(m, d)), None)
        if hit is None:
            row = dict(d)
            row["ids"] = [d["id"]] if d.get("id") else []
            merged.append(row)
            continue
        if d.get("id") and d["id"] not in hit["ids"]:
            hit["ids"].append(d["id"])
        hit["paired"] = bool(hit.get("paired") or d.get("paired"))
        hit["online"] = bool(hit.get("online") or d.get("online"))
        hit["connected"] = bool(hit.get("connected") or d.get("connected"))
        for key in ("battery", "latency"):
            if hit.get(key) is None and d.get(key) is not None:
                hit[key] = d[key]
        hit["last_seen"] = max(hit.get("last_seen") or 0,
                               d.get("last_seen") or 0)
        ips = order_ips(list(hit.get("ips") or []) +
                        list(d.get("ips") or []))
        if ips:
            hit["ips"] = ips
            if not hit.get("ip"):
                hit["ip"] = ips[0]
    merged.sort(key=lambda d: (not d.get("connected"),
                               not d.get("online"),
                               d.get("name", "")))
    return merged

class Host:
    def __init__(self, data_dir=None, input_applier=None, log=None):
        self.data_dir = data_dir or default_data_dir()
        os.makedirs(self.data_dir, exist_ok=True)
        self.log_path = os.path.join(self.data_dir, "lynvia.log")
        self._log_fn = log
        self.settings = dict(DEFAULT_SETTINGS)
        self._load_settings()
        self._migrate_v101_monitor()
        if not self.settings["id"]:
            self.settings["id"] = str(uuid.uuid4())
        if not self.settings["pc_name"]:
            self.settings["pc_name"] = platform.node() or "Windows PC"
        self._save_settings()
        self.input_applier = input_applier  # callable(event_dict) -> str description
        self.lock = threading.RLock()
        self.running = False
        self.started_at = time.time()
        self.pair_code = "%06d" % secrets.randbelow(1000000)
        self.devices = {}        # id -> discovery entry (+latency,last_seen)
        self.session = None      # {id,name,ip,sock,connected_at,last_hb,battery}
        self.user_disconnected = False
        self.state = {k: self.settings[k] for k in
                      ("mic", "speaker", "touchpad", "muted", "speaker_muted",
                       "volume", "sensitivity", "mode")}
        self.state.update({"ptt": False, "battery": None})
        self.mic_level = 0.0; self.spk_level = 0.0
        self.mic_frames = 0; self.spk_frames = 0; self.input_events = 0
        self.last_input = ""; self.latency_ms = None
        self._mic_buf = deque()          # processed PCM frames awaiting playback
        self._mic_last_seq = None
        # Full duplex: mic playback and speaker capture have SEPARATE
        # locks (v1.0.2). In v1.0.1 both directions shared self.lock and
        # send_speaker_pcm held it across conversion + socket sends, so
        # a slow speaker send could stall the mic callback (and vice
        # versa) — mic+speaker together must never starve each other.
        self._mic_buf_lock = threading.Lock()
        self._spk_lock = threading.Lock()
        self._spk_pending = bytearray(); self._spk_seq = 0
        self._log_lines = 0
        self._scroll_acc = [0.0, 0.0]
        self._threads = []; self._sockets = []
        self.audio_status = {"mic_route": "starting", "speaker_source": "starting",
                             "cable_found": False, "vb_cable_found": False,
                             "cable_name": "", "capture_name": "",
                             "vmic_kind": "", "mic_mode": "none",
                             "monitor_on": False, "mic_stream": "",
                             "mic_error": "", "speaker_error": "",
                             "default_output": "", "default_input": "",
                             "default_output_virtual": False,
                             "default_input_virtual": False,
                             "vmic_state": "", "alert": None,
                             "mic_test": {"state": "idle", "message": "",
                                          "at": 0},
                             "outputs": [], "inputs": [], "loopbacks": []}

    # ---------- settings / log ----------
    def _settings_path(self):
        return os.path.join(self.data_dir, "settings.json")

    def _load_settings(self):
        try:
            with open(self._settings_path(), encoding="utf-8") as f:
                self.settings.update(json.load(f))
        except (OSError, ValueError):
            pass

    def _migrate_v101_monitor(self):
        """v1.0.0 defaulted to playing the phone mic on the PC speakers.
        Unless the user explicitly toggled monitor inside v1.0.1
        (monitor_optin_v101), force it off on upgrade — including a legacy
        mic_route pinned to a non-virtual (speaker) device, which resets
        to automatic virtual-microphone routing."""
        if self.settings.get("monitor_optin_v101"):
            return
        self.settings["monitor_speakers"] = False
        route = str(self.settings.get("mic_route", "auto"))
        if route.startswith("device:"):
            from lynvia_vmic import detect_virtual_mic
            if not detect_virtual_mic([{"name": route[7:]}]):
                self.settings["mic_route"] = "auto"

    def _save_settings(self):
        try:
            tmp = self._settings_path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.settings, f, indent=1)
            os.replace(tmp, self._settings_path())
        except OSError as e:
            self.log("settings save failed: %s" % e)

    def log(self, msg):
        line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
        if self._log_fn:
            self._log_fn(line)
        try:
            self._log_lines += 1
            if self._log_lines % 200 == 0 and \
                    os.path.getsize(self.log_path) > 2 * 1024 * 1024:
                os.replace(self.log_path, self.log_path + ".1")
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

    def set_setting(self, key, value):
        with self.lock:
            self.settings[key] = value
            if key == "volume" and value:
                # Moving the volume slider unmutes (v1.0.3): the user
                # clearly wants to hear the phone again. The stored
                # volume itself is never changed by muting, so unmute
                # restores exactly the previous level.
                self.settings["speaker_muted"] = False
                self.state["speaker_muted"] = False
            if key == "monitor_speakers":
                # Toggling in v1.0.1 is the explicit opt-in; migration
                # must never override the user's own choice after this.
                self.settings["monitor_optin_v101"] = True
            self._save_settings()
            if key in self.state:
                self.state[key] = value
        self.send_state()

    # ---------- lifecycle ----------
    def start(self):
        self.running = True
        self.started_at = time.time()
        for target in (self._discovery_loop, self._announce_loop, self._control_loop,
                       self._mic_loop, self._input_loop, self._housekeeping_loop):
            t = threading.Thread(target=target, daemon=True)
            t.start(); self._threads.append(t)
        self.log("Lynvia Host v%s %s started, id=%s ips=%s" %
                 (VERSION, arch_label(), self.settings["id"],
                  ",".join(self.candidate_ips()) or "none"))

    def stop(self):
        self.running = False
        self._close_session(send_bye=True)
        for s in self._sockets:
            try: s.close()
            except OSError: pass
        self.log("host stopped")

    def candidates(self):
        """Ordered candidate dicts: real LAN, Tailscale, other, virtual."""
        return local_candidates()

    def candidate_ips(self):
        """Ordered addresses this host can be reached on (real LAN first;
        a VirtualBox/VMware/Hyper-V/WSL address never leads)."""
        return [c["ip"] for c in self.candidates()]

    def primary_ip(self):
        """First real LAN address if any, else the first candidate."""
        ips = self.candidate_ips()
        return ips[0] if ips else "127.0.0.1"

    def broadcast_interfaces(self):
        """Interfaces discovery broadcast must egress so the phone sees the
        real LAN IP as the packet source (Android uses source as primary
        candidate). Real LAN only; if there is none, the best candidate."""
        cands = self.candidates()
        real_lan = [c["ip"] for c in cands if c["rank"] <= 1]
        if real_lan:
            return real_lan
        return [cands[0]["ip"]] if cands else []

    def _udp(self, port, broadcast=False):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if broadcast:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.bind(("", port)); s.settimeout(0.5)
        self._sockets.append(s)
        return s

    # ---------- discovery ----------
    def announce_payload(self):
        ips = self.candidate_ips() or ["127.0.0.1"]
        return {"app": "lynvia", "v": 1, "id": self.settings["id"],
                "name": self.settings["pc_name"], "type": "pc",
                "ip": ips[0], "ips": ips, "tcp": PORT_CONTROL, "battery": None,
                "paired": bool(self.settings["paired"]),
                "ts": int(time.time() * 1000)}

    def paired_unicast_targets(self):
        """Known addresses of paired phones (settings + live session +
        discovery table). Broadcast does not cross Tailscale, so after
        pairing the announce also goes unicast to these every 1s and
        realtime nearby/heartbeat keep working over Tailscale."""
        own = set(self.candidate_ips())
        targets = []
        with self.lock:
            records = list(self.settings["paired"].items())
            session = dict(self.session) if self.session else None
            devices = {k: dict(v) for k, v in self.devices.items()}
        for did, rec in records:
            cands = list(rec.get("ips") or [])
            if rec.get("ip"):
                cands.append(rec["ip"])
            dev = devices.get(did) or {}
            cands += list(dev.get("ips") or [])
            if dev.get("ip"):
                cands.append(dev["ip"])
            if session and session.get("id") == did and session.get("ip"):
                cands.append(session["ip"])
            for ip in order_ips(cands):
                if ip not in own and ip not in targets:
                    targets.append(ip)
        return targets

    def announce_plan(self):
        """[(destination, bind_ip_or_None)] — broadcast egresses each real
        LAN interface (socket bound to that IP, so the packet source the
        phone sees is the LAN address, never VirtualBox/Tailscale);
        paired-phone unicast goes unbound so OS routing picks the correct
        source per destination (LAN or Tailscale)."""
        plan = []
        for iface in self.broadcast_interfaces():
            plan.append(("255.255.255.255", iface))
            if classify_ip(iface) == "lan":
                plan.append((iface.rsplit(".", 1)[0] + ".255", iface))
        if not plan:
            plan.append(("255.255.255.255", None))
        for ip in self.paired_unicast_targets():
            if (ip, None) not in plan:
                plan.append((ip, None))
        # test harness only (loopback CI where broadcast is blocked)
        for ip in os.environ.get("LYNVIA_EXTRA_ANNOUNCE", "").split(","):
            if ip.strip() and (ip.strip(), None) not in plan:
                plan.append((ip.strip(), None))
        return plan

    def announce_targets(self):
        seen, out = set(), []
        for dest, _ in self.announce_plan():
            if dest not in seen:
                seen.add(dest); out.append(dest)
        return out

    def _announce_socket(self, bind_ip):
        socks = getattr(self, "_announce_socks", None)
        if socks is None:
            socks = self._announce_socks = {}
        if bind_ip not in socks:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            if bind_ip:
                try:
                    s.bind((bind_ip, 0))
                except OSError:
                    pass   # fall back to OS-chosen source
            socks[bind_ip] = s
            self._sockets.append(s)
        return socks[bind_ip]

    def _announce_loop(self):
        while self.running:
            data = json.dumps(self.announce_payload()).encode()
            for dest, bind_ip in self.announce_plan():
                try:
                    self._announce_socket(bind_ip).sendto(
                        data, (dest, PORT_DISCOVERY))
                except OSError:
                    pass
            time.sleep(1.0)

    def _discovery_loop(self):
        try:
            s = self._udp(PORT_DISCOVERY, broadcast=True)
        except OSError as e:
            self.log("discovery bind failed: %s" % e); return
        while self.running:
            try:
                data, addr = s.recvfrom(4096)
            except (socket.timeout, OSError):
                continue
            try:
                msg = json.loads(data.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            self.handle_discovery(msg, addr)

    def handle_discovery(self, msg, addr):
        # Accepted from any source IP: LAN broadcast and Tailscale unicast
        # announces are both valid paths to the same paired phone.
        if msg.get("app") != "lynvia" or not msg.get("id") or \
                msg.get("id") == self.settings["id"]:
            return
        with self.lock:
            old = self.devices.get(msg["id"], {})
            cands = list(msg.get("ips") or [])
            if msg.get("ip"):
                cands.append(msg["ip"])
            cands.append(addr[0])   # the address it actually arrived from
            ips = order_ips(cands) or [addr[0]]
            msg["ips"] = ips
            # Display/preferred address: LAN first. "via" stays honest about
            # the path the latest announce (or pong) actually used.
            msg["ip"] = ips[0]
            msg["seen_ip"] = addr[0]
            msg["best_ip"] = old.get("best_ip") if old.get("best_ip") in ips \
                else addr[0]
            msg["via"] = via_label(msg["best_ip"])
            msg["last_seen"] = time.time()
            msg["latency"] = old.get("latency")
            self.devices[msg["id"]] = msg

    def nearby_devices(self):
        now = time.time(); out = []
        with self.lock:
            for did, d in list(self.devices.items()):
                age = now - d["last_seen"]
                paired = did in self.settings["paired"]
                if age > 4 and not paired:
                    del self.devices[did]; continue
                ips = order_ips(d.get("ips") or ([d["ip"]] if d.get("ip") else [])) \
                    or ([d["ip"]] if d.get("ip") else [])
                connected = bool(self.session and self.session["id"] == did)
                best = self.session["ip"] if connected else \
                    (d.get("best_ip") or d.get("seen_ip") or (ips[0] if ips else ""))
                out.append({**d, "ips": ips, "ip": ips[0] if ips else d.get("ip", ""),
                            "best_ip": best, "via": via_label(best),
                            # a live session is online even if its last
                            # discovery announce aged out
                            "online": age <= 4 or connected,
                            "paired": paired, "connected": connected})
            # paired devices never announced yet still listed (greyed, last seen)
            seen = {d["id"] for d in out}
            for did, p in self.settings["paired"].items():
                if did not in seen:
                    ips = order_ips(list(p.get("ips") or []) +
                                    ([p["ip"]] if p.get("ip") else [])) \
                        or ([p["ip"]] if p.get("ip") else [])
                    out.append({"id": did, "name": p.get("name", "Phone"), "type": "phone",
                                "ip": ips[0] if ips else "", "ips": ips,
                                "best_ip": p.get("ip", ""), "via": via_label(p.get("ip", "")),
                                "battery": None, "online": False,
                                "paired": True, "connected": False,
                                "last_seen": p.get("last_seen", 0), "latency": None})
            # A live session whose announce expired must still show as
            # the connected row (never only a stale paired copy).
            if self.session and not any(d["id"] == self.session["id"]
                                        for d in out):
                rec = self.settings["paired"].get(self.session["id"], {})
                ips = order_ips(list(rec.get("ips") or []) +
                                [self.session["ip"]]) or [self.session["ip"]]
                out.append({"id": self.session["id"],
                            "name": self.session.get("name", "Phone"),
                            "type": "phone", "ip": ips[0], "ips": ips,
                            "best_ip": self.session["ip"],
                            "via": via_label(self.session["ip"]),
                            "battery": self.session.get("battery"),
                            "online": True, "paired": bool(rec),
                            "connected": True,
                            "last_seen": time.time(), "latency": None})
        # One row per physical device: connected copy wins over a stale
        # paired copy of the same phone (same id, or same name + IP).
        return dedupe_devices(out)

    # ---------- control channel ----------
    def _control_loop(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            srv.bind(("", PORT_CONTROL)); srv.listen(4); srv.settimeout(0.5)
        except OSError as e:
            self.log("control bind failed: %s" % e); return
        self._sockets.append(srv)
        while self.running:
            try:
                conn, addr = srv.accept()
            except (socket.timeout, OSError):
                continue
            threading.Thread(target=self._session_loop, args=(conn, addr),
                             daemon=True).start()

    def _send(self, sock, obj):
        try:
            sock.sendall((json.dumps(obj) + "\n").encode())
            return True
        except OSError:
            return False

    def state_message(self):
        s = dict(self.state)
        s.update({"t": "state", "gain": round(min(2.0, 10 ** (self.settings["gain_db"] / 20.0)), 3),
                  "noise_gate": self.settings["noise_gate"],
                  "ptt_enabled": self.settings["ptt_enabled"],
                  "keyboard_media": self.settings["keyboard_media"],
                  "scroll_classic": self.settings["scroll_classic"],
                  "stereo": self.settings["stereo"]})
        return s

    def send_state(self):
        with self.lock:
            sess = self.session
        if sess:
            self._send(sess["sock"], self.state_message())

    def apply_state(self, msg, from_phone=True):
        with self.lock:
            for k in ("mic", "speaker", "touchpad", "muted",
                      "speaker_muted", "volume",
                      "sensitivity", "mode", "ptt", "battery"):
                if k in msg:
                    self.state[k] = msg[k]
                    if k in self.settings:
                        self.settings[k] = msg[k]
            if "gain" in msg and from_phone:
                try:
                    g = max(0.05, min(2.0, float(msg["gain"])))
                    self.settings["gain_db"] = round(20 * math.log10(g))
                except (ValueError, TypeError):
                    pass
            for k in ("noise_gate", "ptt_enabled", "keyboard_media",
                      "scroll_classic", "stereo"):
                if k in msg:
                    self.settings[k] = bool(msg[k])
            self._save_settings()

    def _session_loop(self, conn, addr):
        conn.settimeout(1.0)
        buf = b""; authed_id = None
        try:
            while self.running:
                try:
                    chunk = conn.recv(8192)
                except socket.timeout:
                    if authed_id and self.session and self.session["sock"] is conn:
                        if time.time() - self.session["last_hb"] > 6:
                            self.log("heartbeat timeout, disconnecting %s" % addr[0])
                            break
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if not line.strip():
                        continue
                    try:
                        msg = json.loads(line.decode("utf-8"))
                    except (ValueError, UnicodeDecodeError):
                        continue
                    t = msg.get("t")
                    if t == "pair":
                        if str(msg.get("code")) == self.pair_code and msg.get("id"):
                            token = secrets.token_urlsafe(24)
                            with self.lock:
                                self.settings["paired"][msg["id"]] = {
                                    "token": token, "name": msg.get("name", "Phone"),
                                    "ip": addr[0], "ips": order_ips(msg.get("ips") or []),
                                    "last_seen": time.time()}
                                self._save_settings()
                            self._send(conn, {"t": "paired", "token": token,
                                              "name": self.settings["pc_name"],
                                              "id": self.settings["id"],
                                              "ips": self.candidate_ips()})
                            authed_id = self._adopt_session(conn, addr, msg)
                            self.log("paired %s (%s)" % (msg.get("name"), addr[0]))
                        else:
                            self._send(conn, {"t": "pair_fail"})
                            self.log("pair failed from %s" % addr[0])
                    elif t == "hello":
                        rec = self.settings["paired"].get(msg.get("id", ""))
                        if (rec and secrets.compare_digest(str(rec["token"]),
                                                           str(msg.get("token", "")))
                                and not self.user_disconnected
                                and self.settings["auto_reconnect"]):
                            self._send(conn, {"t": "welcome",
                                              "name": self.settings["pc_name"],
                                              "id": self.settings["id"],
                                              "ips": self.candidate_ips(),
                                              "state": self.state_message()})
                            authed_id = self._adopt_session(conn, addr, msg)
                            self.log("welcome %s (%s)" % (msg.get("name"), addr[0]))
                        else:
                            self._send(conn, {"t": "pair_fail"})
                            self.log("hello rejected from %s" % addr[0])
                    elif authed_id:
                        if t == "heartbeat":
                            with self.lock:
                                if self.session and self.session["sock"] is conn:
                                    self.session["last_hb"] = time.time()
                            self._send(conn, {"t": "heartbeat",
                                              "ts": int(time.time() * 1000)})
                        elif t == "state":
                            self.apply_state(msg)
                        elif t == "bye":
                            raise ConnectionResetError
        except (ConnectionResetError, OSError):
            pass
        finally:
            with self.lock:
                if self.session and self.session["sock"] is conn:
                    pid = self.session["id"]
                    if pid in self.settings["paired"]:
                        self.settings["paired"][pid]["last_seen"] = time.time()
                        self._save_settings()
                    self.session = None
                    self.mic_level = self.spk_level = 0.0
                    self.log("phone disconnected")
            try: conn.close()
            except OSError: pass

    def _adopt_session(self, conn, addr, msg):
        with self.lock:
            if self.session and self.session["sock"] is not conn:
                try: self.session["sock"].close()
                except OSError: pass
            # Session IP is the actual TCP source IP — LAN or Tailscale,
            # whichever path the phone connected on. Mic/input are accepted
            # from exactly this IP and speaker packets go back to it.
            self.session = {"id": msg.get("id"), "name": msg.get("name", "Phone"),
                            "ip": addr[0], "sock": conn,
                            "connected_at": time.time(), "last_hb": time.time(),
                            "battery": msg.get("battery")}
            rec = self.settings["paired"].get(msg.get("id"))
            if rec is not None:
                rec["ip"] = addr[0]; rec["last_seen"] = time.time()
                if msg.get("ips"):
                    rec["ips"] = order_ips(msg["ips"])
                self._save_settings()
            self.user_disconnected = False
            with self._mic_buf_lock:
                self._mic_buf.clear()
            self._mic_last_seq = None
        self.send_state()
        return msg.get("id")

    def _close_session(self, send_bye=False):
        with self.lock:
            sess, self.session = self.session, None
        if sess:
            if send_bye:
                self._send(sess["sock"], {"t": "bye"})
            try: sess["sock"].close()
            except OSError: pass
        self.mic_level = self.spk_level = 0.0

    def disconnect_user(self):
        self.user_disconnected = True
        self._close_session(send_bye=True)
        self.log("disconnected by user (auto-reconnect paused until Reconnect)")

    def reconnect_user(self):
        self.user_disconnected = False
        self.log("reconnect armed; waiting for phone hello")

    def request_connect(self, device, sock=None):
        """One-tap connect: nudge a paired phone to hello us (phone also
        auto-reconnects on its own). Sent to every candidate address so it
        works over LAN and Tailscale; harmless if the phone ignores it."""
        self.user_disconnected = False
        targets = order_ips(list(device.get("ips") or []) +
                            ([device["ip"]] if device.get("ip") else []))
        if targets:
            s = sock or socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            ips = self.candidate_ips()
            msg = {"t": "connect_request", "id": self.settings["id"],
                   "name": self.settings["pc_name"],
                   "ip": ips[0] if ips else self.primary_ip(), "ips": ips,
                   "tcp": PORT_CONTROL}
            for ip in targets:
                try: s.sendto(json.dumps(msg).encode(), (ip, PORT_INPUT))
                except OSError: pass
            if sock is None:
                s.close()
        self.log("connect requested from %s" % device.get("name"))

    def forget_device(self, did):
        with self.lock:
            self.settings["paired"].pop(did, None)
            self._save_settings()
            if self.session and self.session["id"] == did:
                self._close_session(send_bye=True)
        self.log("forgot paired device %s" % did)

    def regenerate_code(self):
        self.pair_code = "%06d" % secrets.randbelow(1000000)
        return self.pair_code

    def pair_uri(self):
        ips = self.candidate_ips() or ["127.0.0.1"]
        return ("lynvia://pair?ip=%s&ips=%s&port=%d&code=%s&id=%s" %
                (ips[0], ",".join(ips), PORT_CONTROL, self.pair_code,
                 self.settings["id"]))

    # ---------- audio: mic in ----------
    def _mic_loop(self):
        try:
            s = self._udp(PORT_MIC)
        except OSError as e:
            self.log("mic bind failed: %s" % e); return
        while self.running:
            try:
                data, addr = s.recvfrom(8192)
            except (socket.timeout, OSError):
                continue
            self.handle_mic(data, addr)

    def handle_mic(self, data, addr):
            if len(data) < 12 or data[:2] != b"LY" or data[2] != 1:
                return
            with self.lock:
                sess = self.session
            if not sess or addr[0] != sess["ip"] or not self.state["mic"]:
                return
            seq = struct.unpack(">I", data[4:8])[0]
            # 12-byte header: "LY" + stream + pad + seq + ts; payload length
            # comes from the datagram size (confirmed with Android side).
            pcm = data[12:]
            if self._mic_last_seq is not None and seq <= self._mic_last_seq \
                    and self._mic_last_seq - seq < 100000:
                return  # late/duplicate
            self._mic_last_seq = seq
            pcm = self._process_mic(pcm)
            self.mic_level = rms_level(pcm)
            self.mic_frames += 1
            with self._mic_buf_lock:
                self._mic_buf.append(pcm)
                target = 12 if self.state["mode"] == "quality" else 4  # ~120/30-40ms
                while len(self._mic_buf) > target + 8:
                    self._mic_buf.popleft()

    def _process_mic(self, pcm):
        silent = (self.state["muted"] or
                  (self.settings["ptt_enabled"] and not self.state["ptt"]))
        if silent:
            return b"\x00" * len(pcm)
        gain = 10 ** (self.settings["gain_db"] / 20.0)
        if self.settings["noise_gate"] and rms_level(pcm) < 0.008:
            return b"\x00" * len(pcm)
        if abs(gain - 1.0) < 0.01:
            return pcm
        a = array("h"); a.frombytes(pcm[: len(pcm) // 2 * 2])
        for i, v in enumerate(a):
            a[i] = max(-32768, min(32767, int(v * gain)))
        return a.tobytes()

    def pull_mic_pcm(self, nbytes):
        """Called by the playback stream callback (Windows) — jitter buffer out,
        silence on underrun (concealment)."""
        out = bytearray()
        with self._mic_buf_lock:
            while len(out) < nbytes and self._mic_buf:
                frame = self._mic_buf.popleft()
                need = nbytes - len(out)
                if len(frame) > need:
                    out += frame[:need]
                    self._mic_buf.appendleft(frame[need:])
                else:
                    out += frame
        if len(out) < nbytes:
            out += b"\x00" * (nbytes - len(out))
        return bytes(out)

    # ---------- audio: speaker out ----------
    def send_speaker_pcm(self, pcm_stereo_48k):
        """Packetize captured PC audio to the phone. Returns frames sent.
        Full duplex (v1.0.2): the session snapshot is taken under the
        main lock, but conversion, packetizing and the socket sends run
        under the speaker-only lock — a slow/blocked speaker send can
        never stall the microphone callback, and vice versa."""
        with self.lock:
            sess = dict(self.session) if self.session else None
            speaker_on = self.state["speaker"]
            speaker_muted = bool(self.state.get("speaker_muted"))
            stereo = self.settings["stereo"]
            mode = self.state["mode"]
        if not sess or not speaker_on:
            self.spk_level = 0.0
            return 0
        if speaker_muted:
            # Mute = silence on the wire, NOT a stopped stream: packets
            # keep flowing (connection/jitter buffer stay live), the
            # phone hears nothing, unmute is instant at the old volume.
            pcm_stereo_48k = b"\x00" * len(pcm_stereo_48k)
        with self._spk_lock:
            if not stereo:
                a = array("h"); a.frombytes(pcm_stereo_48k[: len(pcm_stereo_48k) // 4 * 4])
                for i in range(0, len(a), 2):
                    m = (a[i] + a[i + 1]) // 2
                    a[i] = a[i + 1] = m
                pcm_stereo_48k = a.tobytes()
            self.spk_level = rms_level(pcm_stereo_48k)
            self._spk_pending += pcm_stereo_48k
            frame_bytes = 3840 if mode == "quality" else 1920
            sent = 0
            sock = getattr(self, "_spk_sock", None)
            if sock is None:
                sock = self._spk_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self._sockets.append(sock)
            while len(self._spk_pending) >= frame_bytes:
                frame = bytes(self._spk_pending[:frame_bytes])
                del self._spk_pending[:frame_bytes]
                self._spk_seq += 1
                header = (b"LY" + bytes([2, 0]) +
                          struct.pack(">II", self._spk_seq,
                                      int(time.time() * 1000) & 0xFFFFFFFF))
                try:
                    sock.sendto(header + frame, (sess["ip"], PORT_SPEAKER))
                    sent += 1; self.spk_frames += 1
                except OSError:
                    break
            return sent

    # ---------- input + ping ----------
    def _input_loop(self):
        try:
            s = self._udp(PORT_INPUT)
        except OSError as e:
            self.log("input bind failed: %s" % e); return
        self._input_sock = s
        while self.running:
            try:
                data, addr = s.recvfrom(8192)
            except (socket.timeout, OSError):
                continue
            try:
                msg = json.loads(data.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            self.handle_input(msg, addr, s)

    def handle_input(self, msg, addr, reply_sock=None):
            s = reply_sock
            t = msg.get("t")
            if t == "ping":
                if s is not None:
                    try:
                        s.sendto(json.dumps({"t": "pong", "ts": msg.get("ts")}).encode(), addr)
                    except OSError:
                        pass
                return {"t": "pong", "ts": msg.get("ts")}
            if t == "pong":
                rtt = int(time.time() * 1000) - int(msg.get("ts") or 0)
                if 0 <= rtt < 10000:
                    with self.lock:
                        for d in self.devices.values():
                            if addr[0] in (d.get("ips") or []) or \
                                    d.get("ip") == addr[0]:
                                # Pong proves this candidate is reachable:
                                # it becomes the best/current path.
                                d["latency"] = rtt
                                d["best_ip"] = addr[0]
                                d["via"] = via_label(addr[0])
                        if self.session and self.session["ip"] == addr[0]:
                            self.latency_ms = rtt
                return None
            with self.lock:
                sess = self.session
            if not sess or addr[0] != sess["ip"]:
                return None
            if t in ("move", "click", "scroll") and not self.state["touchpad"]:
                return None
            if t in ("key", "keycode", "media") and not self.settings["keyboard_media"]:
                return None
            if t == "scroll" and self.settings["scroll_classic"]:
                msg = dict(msg); msg["dy"] = -float(msg.get("dy", 0))
                msg["dx"] = -float(msg.get("dx", 0))
            desc = ""
            if self.input_applier:
                try:
                    desc = self.input_applier(msg) or ""
                except Exception as e:  # never let input kill the host
                    self.log("input apply failed: %s" % e)
            self.input_events += 1
            self.last_input = desc or t

    def _housekeeping_loop(self):
        last_ping = 0; last_level = 0; last_hb = 0
        while self.running:
            now = time.time()
            if now - last_ping >= 2:
                last_ping = now
                s = getattr(self, "_input_sock", None)
                if s:
                    for ip in self.ping_targets():
                        try:
                            s.sendto(json.dumps(
                                {"t": "ping", "ts": int(now * 1000)}).encode(),
                                (ip, PORT_INPUT))
                        except OSError:
                            pass
            with self.lock:
                sess = self.session
            if sess and now - last_hb >= 2:
                last_hb = now
                self._send(sess["sock"], {"t": "heartbeat", "ts": int(now * 1000)})
            if sess and now - last_level >= 0.1:
                last_level = now
                self._send(sess["sock"], {"t": "level",
                                          "mic": round(self.mic_level, 3),
                                          "speaker": round(self.spk_level, 3)})
            if not sess:
                self.mic_level = self.spk_level = 0.0
                self.latency_ms = None
            time.sleep(0.05)

    def ping_targets(self):
        """Every candidate address of every online listed device (best
        first), plus the live session IP. The pong that comes back proves
        the reachable path and updates latency + best_ip/via."""
        targets = []
        for d in self.nearby_devices():
            if d.get("online"):
                for ip in d.get("ips") or ([d["ip"]] if d.get("ip") else []):
                    if ip not in targets:
                        targets.append(ip)
        with self.lock:
            sess_ip = self.session["ip"] if self.session else None
        if sess_ip and sess_ip not in targets:
            targets.append(sess_ip)
        return targets

    # ---------- snapshot for UI ----------
    def snapshot(self):
        with self.lock:
            sess = dict(self.session) if self.session else None
            if sess:
                sess.pop("sock", None)
            return {"session": sess, "state": dict(self.state),
                    "settings": dict(self.settings), "devices": self.nearby_devices(),
                    "mic_level": self.mic_level, "spk_level": self.spk_level,
                    "latency_ms": self.latency_ms, "pair_code": self.pair_code,
                    "pair_uri": self.pair_uri(), "ip": self.primary_ip(),
                    "ips": self.candidate_ips(), "adapters": self.candidates(),
                    "uptime": int(time.time() - self.started_at),
                    "user_disconnected": self.user_disconnected,
                    "last_input": self.last_input,
                    "audio": dict(self.audio_status)}
