package com.lynvia.app;

import android.Manifest;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.media.AudioAttributes;
import android.media.AudioDeviceInfo;
import android.media.AudioFocusRequest;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioRecord;
import android.media.AudioTrack;
import android.media.MediaRecorder;
import android.media.audiofx.AcousticEchoCanceler;
import android.media.audiofx.AutomaticGainControl;
import android.media.audiofx.NoiseSuppressor;
import android.net.wifi.WifiManager;
import android.os.BatteryManager;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.net.ConnectException;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.InterfaceAddress;
import java.net.NetworkInterface;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Enumeration;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * Lynvia engine: discovery, pairing, control channel, mic/speaker audio and
 * input — exactly per ~/workspace/lynvia/protocol/PROTOCOL.md.
 *
 * Ports: UDP 47810 discovery, TCP 47811 control, UDP 47812 mic,
 * UDP 47813 speaker, UDP 47814 input + ping/pong.
 * Audio header (12 bytes): "LY" | stream u8 | pad u8 | seq u32 BE | ts u32 BE.
 * Payload length is taken from the datagram length (spec arithmetic:
 * 2+1+1pad+4+4 = 12, so there is no payload_len field inside the 12 bytes).
 */
public final class Engine {

    public interface Listener {
        void onState(String json);
        void onDevices(String json);
        void onLevel(double mic, double speaker);
        /** isError events stay on screen longer in the UI (readable). */
        void onEvent(String message, boolean isError);
    }

    static final int PORT_DISCOVERY = 47810;
    static final int PORT_CONTROL   = 47811;
    static final int PORT_MIC       = 47812;
    static final int PORT_SPEAKER   = 47813;
    static final int PORT_INPUT     = 47814;
    static final int SAMPLE_RATE    = 48000;

    private static Engine instance;
    public static synchronized Engine get(Context ctx) {
        if (instance == null) instance = new Engine(ctx.getApplicationContext());
        return instance;
    }

    private final Context ctx;
    final Prefs prefs;
    private final List<Listener> listeners = new CopyOnWriteArrayList<>();

    // ---- runtime state ----
    private volatile boolean running = false;
    private volatile boolean uiVisible = false;
    private volatile String status = "searching"; // searching|connecting|connected
    private volatile String pcName = null;
    private volatile String pcIp = null;
    private volatile String pcId = null;
    private volatile long connectedSince = 0;
    private volatile int latencyMs = -1;
    private volatile double micLevel = 0, speakerLevel = 0;
    private volatile boolean pttHeld = false;
    private volatile boolean suppressAuto = false;
    private volatile boolean micRestart = false;

    // ---- live audio diagnostics (pushed to UI 1 Hz in stateJson "audio") ----
    // Mic and speaker are fully independent channels: either toggle can be
    // ON alone, both ON together is the normal full-duplex state. Neither
    // loop ever checks the other channel's toggle.
    private volatile boolean micActive = false, speakerActive = false;
    private volatile long micFramesRead = 0, micFramesSent = 0;
    private volatile long micLastSentAt = 0, micSendErrors = 0;
    private volatile long micLastNonZeroAt = 0;
    private volatile String micError = null, micSourceName = null;
    private volatile String micRoute = "—", speakerRoute = "—";
    private volatile String effectsStatus = "—";
    private volatile long speakerFramesRx = 0, speakerFramesPlayed = 0;
    private volatile long speakerLastRxAt = 0, speakerRxWhileOff = 0;
    private volatile long speakerGaps = 0, speakerDroppedLate = 0;
    private volatile String speakerError = null, speakerFromIp = null;
    private volatile boolean speakerPrimed = false;
    private volatile int jitterBufferedMs = 0;
    private volatile String btOutput = null;
    private volatile String focusStatus = "not requested";
    private volatile boolean focusHeld = false;
    private volatile AudioRecord currentRec = null;
    private volatile AudioTrack currentTrack = null;
    private final AudioManager audioManager;
    private AudioFocusRequest focusRequest = null;

    static final class Device {
        String id, name, type;
        /** Display/preferred address: the discovery packet SOURCE ip. */
        String ip;
        /** Packet source of the last announce — primary candidate. */
        String sourceIp;
        /** Announced candidate list ("ips"), ordered LAN>Tailscale>other. */
        List<String> ips = new ArrayList<>();
        Integer battery;
        long lastSeen;
        int latency = -1;

        /**
         * Connect candidates: source IP first (that path provably works —
         * the announce arrived from it; the announced list may lead with a
         * virtual adapter like VirtualBox 192.168.56.1), then announced
         * fallbacks in LAN-first order.
         */
        List<String> candidates() {
            return IpCandidates.sourceFirst(sourceIp, ips);
        }
    }
    private final Map<String, Device> devices = new ConcurrentHashMap<>();

    // pending manual target (pair or hello)
    private static final class Target {
        /** Ordered candidates, tried in order until one answers. */
        List<String> ips = new ArrayList<>();
        String id, code, name;
        int port = PORT_CONTROL;
        boolean pair;
        /** User-initiated (pair / one-tap): failures are reported. */
        boolean manual;
    }
    private volatile Target manualTarget = null;
    /** Bumped when the user cancels/replaces a connect attempt. */
    private volatile int connectGeneration = 0;

    // ---- connection diagnostic (pushed to UI in stateJson) ----
    /** ip -> reachable|refused|timeout|unreachable|no_reply|closed|error */
    private final Map<String, String> diagResults = new ConcurrentHashMap<>();
    private volatile boolean diagTesting = false;
    private volatile long diagTestedAt = 0;

    // control socket
    private volatile Socket controlSocket = null;
    private volatile OutputStreamWriter controlOut = null;
    private volatile long lastRx = 0, lastHeartbeatSent = 0, connectStartedAt = 0;
    private final Object controlWriteLock = new Object();

    // sockets
    private DatagramSocket discoverySocket, inputSocket, micSocket, speakerSocket;
    private WifiManager.MulticastLock multicastLock;
    private PowerManager.WakeLock wakeLock;
    private WifiManager.WifiLock wifiLock;

    private final List<Thread> threads = new ArrayList<>();

    private Engine(Context ctx) {
        this.ctx = ctx;
        this.prefs = new Prefs(ctx);
        this.audioManager = (AudioManager) ctx.getSystemService(Context.AUDIO_SERVICE);
    }

    public void addListener(Listener l) { if (!listeners.contains(l)) listeners.add(l); }
    public void removeListener(Listener l) { listeners.remove(l); }
    public boolean isConnected() { return "connected".equals(status); }
    public boolean isRunning() { return running; }
    public void setUiVisible(boolean v) {
        if (v && !uiVisible) micRestart = true; // un-silence capture after background
        uiVisible = v;
    }

    // ============================================================ lifecycle
    public synchronized void start() {
        if (running) return;
        running = true;
        acquireLocks();
        spawn("lynvia-discovery-rx", this::discoveryReceiveLoop);
        spawn("lynvia-announce", this::announceLoop);
        spawn("lynvia-manager", this::managerLoop);
        spawn("lynvia-mic", this::micLoop);
        spawn("lynvia-speaker-rx", this::speakerReceiveLoop);
        spawn("lynvia-speaker-play", this::speakerPlayoutLoop);
        spawn("lynvia-pong", this::pongLoop);
        pushState(); pushDevices();
    }

    public synchronized void stopAll() {
        running = false;
        abandonFocus();
        micActive = false; speakerActive = false;
        connectGeneration++;
        sendControl(obj("t","bye"), true);
        closeControl();
        for (DatagramSocket s : new DatagramSocket[]{
                discoverySocket, inputSocket, micSocket, speakerSocket}) {
            try { if (s != null) s.close(); } catch (Exception ignored) {}
        }
        discoverySocket = inputSocket = micSocket = speakerSocket = null;
        releaseLocks();
        status = "searching"; pcName = null; pcIp = null; pcId = null; latencyMs = -1;
        pushState();
    }

    private interface ThrowingRunnable { void run() throws Exception; }
    private void spawn(String name, ThrowingRunnable r) {
        Thread t = new Thread(() -> {
            while (running) {
                try { r.run(); }
                catch (Exception e) {
                    if (!running) return;
                    sleep(500);
                }
            }
        }, name);
        t.setDaemon(true);
        t.start();
        threads.add(t);
    }

    private void acquireLocks() {
        try {
            PowerManager pm = (PowerManager) ctx.getSystemService(Context.POWER_SERVICE);
            if (pm != null) {
                wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "lynvia:link");
                wakeLock.setReferenceCounted(false);
                wakeLock.acquire();
            }
        } catch (Exception ignored) {}
        try {
            WifiManager wm = (WifiManager) ctx.getSystemService(Context.WIFI_SERVICE);
            if (wm != null) {
                multicastLock = wm.createMulticastLock("lynvia-discovery");
                multicastLock.setReferenceCounted(false);
                multicastLock.acquire();
                int mode = android.os.Build.VERSION.SDK_INT >= 29
                        ? WifiManager.WIFI_MODE_FULL_LOW_LATENCY
                        : WifiManager.WIFI_MODE_FULL_HIGH_PERF;
                wifiLock = wm.createWifiLock(mode, "lynvia-audio");
                wifiLock.setReferenceCounted(false);
                wifiLock.acquire();
            }
        } catch (Exception ignored) {}
    }

    private void releaseLocks() {
        try { if (wakeLock != null && wakeLock.isHeld()) wakeLock.release(); } catch (Exception ignored) {}
        try { if (multicastLock != null && multicastLock.isHeld()) multicastLock.release(); } catch (Exception ignored) {}
        try { if (wifiLock != null && wifiLock.isHeld()) wifiLock.release(); } catch (Exception ignored) {}
    }

    // ============================================================ discovery
    private void discoveryReceiveLoop() throws Exception {
        try { discoveryReceiveLoopInner(); }
        catch (Exception e) {
            try { if (discoverySocket != null) discoverySocket.close(); } catch (Exception ignored) {}
            discoverySocket = null;
            throw e;
        }
    }
    private void discoveryReceiveLoopInner() throws Exception {
        if (discoverySocket == null || discoverySocket.isClosed()) {
            discoverySocket = new DatagramSocket(null);
            discoverySocket.setReuseAddress(true);
            discoverySocket.setBroadcast(true);
            discoverySocket.bind(new InetSocketAddress(PORT_DISCOVERY));
        }
        byte[] buf = new byte[2048];
        while (running) {
            DatagramPacket p = new DatagramPacket(buf, buf.length);
            discoverySocket.receive(p);
            try {
                JSONObject o = new JSONObject(new String(
                        p.getData(), 0, p.getLength(), StandardCharsets.UTF_8));
                if (!"lynvia".equals(o.optString("app"))) continue;
                String id = o.optString("id");
                if (id.isEmpty() || id.equals(prefs.id())) continue;
                Device d = devices.get(id);
                if (d == null) { d = new Device(); d.id = id; devices.put(id, d); }
                d.name = o.optString("name", "Device");
                d.type = o.optString("type", "pc");
                // Packet SOURCE is the primary candidate: that path works,
                // since this announce arrived from it. The announced list
                // may lead with a virtual adapter (e.g. VirtualBox
                // 192.168.56.1) that the phone cannot reach.
                String sourceIp = p.getAddress() != null
                        ? p.getAddress().getHostAddress() : null;
                List<String> announced = parseIps(o);
                if (announced.isEmpty() && sourceIp != null) announced.add(sourceIp);
                d.sourceIp = sourceIp;
                d.ips = IpCandidates.order(announced);
                d.ip = sourceIp != null ? sourceIp
                        : (d.ips.isEmpty() ? "" : d.ips.get(0));
                d.battery = o.isNull("battery") ? null : o.optInt("battery");
                d.lastSeen = System.currentTimeMillis();
                // reconcile pairing recorded by IP (manual-IP pairing)
                if (prefs.pairedToken() != null && !id.equals(prefs.pairedId())
                        && (d.candidates().contains(prefs.pairedIp())
                            || d.candidates().stream()
                                    .anyMatch(prefs.pairedIps()::contains))) {
                    prefs.savePairing(id, prefs.pairedToken(),
                            prefs.pairedName() != null ? prefs.pairedName() : d.name,
                            prefs.pairedIp(), d.candidates());
                }
                if (prefs.isPaired(id)) prefs.touchPaired(d.name, d.candidates());
                pushDevicesThrottled();
            } catch (Exception ignored) {}
        }
    }

    private void announceLoop() {
        while (running) {
            try {
                JSONObject o = new JSONObject();
                o.put("app", "lynvia"); o.put("v", 1);
                o.put("id", prefs.id());
                o.put("name", prefs.deviceName());
                o.put("type", "phone");
                // protocol v1.1: own IPs ordered LAN > Tailscale > other
                List<String> myIps = localIps();
                o.put("ip", myIps.isEmpty() ? "" : myIps.get(0));
                o.put("ips", new JSONArray(myIps));
                o.put("tcp", PORT_CONTROL);
                Integer b = batteryPct();
                o.put("battery", b != null ? b : JSONObject.NULL);
                o.put("paired", prefs.pairedToken() != null);
                o.put("ts", System.currentTimeMillis());
                byte[] data = o.toString().getBytes(StandardCharsets.UTF_8);
                DatagramSocket s = discoverySocket;
                if (s != null && !s.isClosed()) {
                    for (InetAddress dst : broadcastAddresses()) {
                        try { s.send(new DatagramPacket(data, data.length, dst, PORT_DISCOVERY)); }
                        catch (Exception ignored) {}
                    }
                    // Broadcast does not cross Tailscale: after pairing also
                    // announce UNICAST to every paired-PC candidate so the
                    // PC's nearby/heartbeat view stays realtime over
                    // Tailscale too. Accept-side handles any source.
                    if (prefs.pairedToken() != null) {
                        for (String pc : pairedCandidates()) {
                            try {
                                s.send(new DatagramPacket(data, data.length,
                                        InetAddress.getByName(pc), PORT_DISCOVERY));
                            } catch (Exception ignored) {}
                        }
                    }
                }
            } catch (Exception ignored) {}
            sleep(1000);
        }
    }

    private List<InetAddress> broadcastAddresses() {
        List<InetAddress> out = new ArrayList<>();
        try { out.add(InetAddress.getByName("255.255.255.255")); } catch (Exception ignored) {}
        try {
            Enumeration<NetworkInterface> ifs = NetworkInterface.getNetworkInterfaces();
            while (ifs.hasMoreElements()) {
                NetworkInterface ni = ifs.nextElement();
                if (!ni.isUp() || ni.isLoopback()) continue;
                for (InterfaceAddress ia : ni.getInterfaceAddresses()) {
                    InetAddress bc = ia.getBroadcast();
                    if (bc != null && !out.contains(bc)) out.add(bc);
                }
            }
        } catch (Exception ignored) {}
        return out;
    }

    // ============================================================ manager: connect / heartbeat / ping / levels
    private void managerLoop() {
        long lastPing = 0, lastLevelPush = 0, lastLevelSend = 0, lastDirectTry = 0, lastDiagPush = 0;
        int backoffIdx = 0;
        long nextAttemptAt = 0;
        int[] backoff = {1000, 2000, 4000, 8000};
        while (running) {
            long now = System.currentTimeMillis();

            // heartbeat + watchdog
            if (controlSocket != null) {
                if (now - lastHeartbeatSent >= 2000) {
                    lastHeartbeatSent = now;
                    if (!sendControl(obj("t","heartbeat","ts",now), false)) {
                        closeControl();
                    }
                }
                if (controlSocket != null && lastRx > 0 && now - lastRx > 6000) {
                    closeControl(); // 6s silence = disconnected -> auto-reconnect
                }
                if (controlSocket != null && !isConnected()
                        && connectStartedAt > 0 && now - connectStartedAt > 6000) {
                    closeControl(); // no welcome/paired within 6s: retry with backoff
                }
            }

            // connection attempts (manual pair/connect never waits out
            // the auto-reconnect backoff)
            if (controlSocket == null
                    && (now >= nextAttemptAt || manualTarget != null)) {
                Target t = manualTarget;
                boolean manual = t != null;
                if (t == null && prefs.autoConnect() && !suppressAuto
                        && prefs.pairedToken() != null) {
                    Device d = devices.get(prefs.pairedId());
                    if (d != null && now - d.lastSeen < 4000 && "pc".equals(d.type)) {
                        // fresh source IP first, then last working + stored
                        t = new Target();
                        t.ips = autoCandidates(d);
                        t.id = d.id; t.name = d.name; t.pair = false;
                    } else if (!prefs.pairedIps().isEmpty()
                            && now - lastDirectTry > 15000) {
                        // Broadcast may be filtered / not cross Tailscale:
                        // walk the stored candidate list directly.
                        lastDirectTry = now;
                        t = new Target();
                        t.ips = autoCandidates(null);
                        t.id = prefs.pairedId(); t.name = prefs.pairedName();
                        t.pair = false;
                    }
                }
                if (t != null && !t.ips.isEmpty()) {
                    boolean ok = tryConnect(t);
                    if (ok) {
                        backoffIdx = 0;
                        if (manual) manualTarget = null;
                    } else {
                        if (manual) manualTarget = null; // reported; wait for user
                        nextAttemptAt = System.currentTimeMillis()
                                + backoff[Math.min(backoffIdx++, backoff.length - 1)];
                    }
                }
            }

            // ping listed PCs every 2s
            if (now - lastPing >= 2000) {
                lastPing = now;
                for (Device d : devices.values()) {
                    if ("pc".equals(d.type) && now - d.lastSeen < 4000
                            && d.ip != null && !d.ip.isEmpty()) {
                        // ping the source address we actually hear it from
                        sendInputRaw(d.ip, obj("t","ping","ts",now));
                    }
                }
                if (isConnected() && pcIp != null) {
                    sendInputRaw(pcIp, obj("t","ping","ts",now));
                }
                pushDevicesThrottled();
            }

            // levels to UI 10Hz, to PC 5Hz
            if (now - lastLevelPush >= 100) {
                lastLevelPush = now;
                double m = audibleMic() ? micLevel : 0;
                for (Listener l : listeners) l.onLevel(m, speakerLevel);
            }
            if (isConnected() && now - lastLevelSend >= 200) {
                lastLevelSend = now;
                sendControl(obj("t","level","mic",audibleMic()?micLevel:0,"speaker",speakerLevel), false);
            }
            // audio route / Bluetooth / focus / frame counters to UI 1 Hz
            // so the user can see which direction is actually flowing
            if (now - lastDiagPush >= 1000) {
                lastDiagPush = now;
                updateAudioDiag();
                if (isConnected() || uiVisible) pushState();
            }
            sleep(100);
        }
    }

    /** Outcome of one candidate's pair/hello handshake. */
    private static final class Handshake {
        final CountDownLatch done = new CountDownLatch(1);
        volatile String outcome = null; // ok | pair_fail | closed
    }

    private static String classifyConnectError(Exception e) {
        if (e instanceof SocketTimeoutException) return "timeout";
        String m = String.valueOf(e.getMessage()).toLowerCase();
        if (e instanceof ConnectException) {
            if (m.contains("refused")) return "refused";
            if (m.contains("unreachable") || m.contains("no route")) return "unreachable";
            if (m.contains("timed out") || m.contains("timeout")) return "timeout";
            return "refused";
        }
        if (m.contains("timed out") || m.contains("timeout")) return "timeout";
        if (m.contains("unreachable") || m.contains("no route")) return "unreachable";
        if (m.contains("refused")) return "refused";
        return "error";
    }

    /**
     * Try every candidate IN ORDER until one answers the pair/hello
     * handshake. Never dead-ends on a single unreachable IP (the v1.0.0
     * bug: one announced virtual-adapter/Tailscale address, generic
     * truncated toast). Per-candidate TCP timeout ~2.5s pair / ~2s
     * reconnect, handshake reply wait 4s pair / 3s reconnect.
     * Manual attempts report a specific, full failure message; automatic
     * reconnect stays silent (diagnostic card shows per-IP results).
     */
    private boolean tryConnect(Target t) {
        int gen = connectGeneration;
        status = "connecting"; pushState();
        List<String> tried = new ArrayList<>();
        List<String> results = new ArrayList<>();
        for (String ip : t.ips) {
            if (!running || gen != connectGeneration) return false;
            tried.add(ip);
            Socket s = new Socket();
            Handshake hs = new Handshake();
            try {
                s.connect(new InetSocketAddress(ip, t.port), t.pair ? 2500 : 2000);
                s.setTcpNoDelay(true);
                controlSocket = s;
                controlOut = new OutputStreamWriter(
                        s.getOutputStream(), StandardCharsets.UTF_8);
                lastRx = System.currentTimeMillis();
                connectStartedAt = lastRx;
                lastHeartbeatSent = 0;
                pcIp = ip; pcId = t.id;
                if (t.name != null) pcName = t.name;
                JSONObject hello = new JSONObject();
                if (t.pair) {
                    hello.put("t", "pair"); hello.put("code", t.code);
                } else {
                    hello.put("t", "hello"); hello.put("token", prefs.pairedToken());
                }
                hello.put("id", prefs.id());
                hello.put("name", prefs.deviceName());
                // reader first so a fast reply is never missed
                Thread reader = new Thread(
                        () -> controlReaderLoop(s, t, ip, hs), "lynvia-control-rx");
                reader.setDaemon(true);
                reader.start();
                if (!sendControl(hello, false)) throw new Exception("write failed");
                boolean answered = hs.done.await(t.pair ? 4000 : 3000,
                        TimeUnit.MILLISECONDS);
                if (answered && "ok".equals(hs.outcome)) {
                    diagResults.put(ip, "reachable");
                    diagTestedAt = System.currentTimeMillis();
                    pushState();
                    return true;
                }
                if (answered && "pair_fail".equals(hs.outcome)) {
                    // Same PC on every candidate: a wrong code / rejected
                    // token will fail everywhere. Stop, say exactly that.
                    diagResults.put(ip, "reachable");
                    closeControl();
                    status = "searching"; pushState(); pushDevices();
                    if (t.manual || t.pair) {
                        event(t.pair
                                ? "Pairing code was not accepted — check the "
                                  + "6-digit code shown on the PC and try again."
                                : "The PC did not accept the saved pairing — "
                                  + "pair again with the code shown on the PC.",
                                true);
                    }
                    return false;
                }
                String result = answered ? "closed" : "no_reply";
                results.add(result);
                diagResults.put(ip, result);
                closeControl();
            } catch (Exception e) {
                String result = classifyConnectError(e);
                results.add(result);
                diagResults.put(ip, result);
                try { s.close(); } catch (Exception ignored) {}
                if (controlSocket == s) { controlSocket = null; controlOut = null; }
            }
            status = "connecting"; // still walking candidates
            pushState(); // diagnostic updates live per candidate
        }
        status = "searching"; pushState(); pushDevices();
        if ((t.manual || t.pair) && gen == connectGeneration) {
            event(IpCandidates.failureMessage(tried, results), true);
        }
        return false;
    }

    private void controlReaderLoop(Socket s, Target t, String ip, Handshake hs) {
        try {
            BufferedReader br = new BufferedReader(
                    new InputStreamReader(s.getInputStream(), StandardCharsets.UTF_8));
            String line;
            while (running && (line = br.readLine()) != null) {
                lastRx = System.currentTimeMillis();
                JSONObject o;
                try { o = new JSONObject(line); } catch (Exception e) { continue; }
                String type = o.optString("t");
                switch (type) {
                    case "welcome": {
                        pcName = o.optString("name", pcName);
                        // protocol v1.1: reply carries id + candidate ips
                        String wid = o.optString("id", "");
                        if (!wid.isEmpty()) pcId = wid;
                        List<String> replyIps = parseIps(o);
                        if (pcId != null && prefs.pairedToken() != null) {
                            if (!pcId.equals(prefs.pairedId())) {
                                prefs.savePairing(pcId, prefs.pairedToken(),
                                        pcName != null ? pcName : prefs.pairedName(),
                                        ip, IpCandidates.mergeOrdered(
                                                t.ips, replyIps));
                            } else {
                                prefs.refreshPairedIps(
                                        IpCandidates.mergeOrdered(t.ips, replyIps),
                                        ip);
                            }
                        }
                        onConnected(t);
                        hs.outcome = "ok"; hs.done.countDown();
                        JSONObject st = o.optJSONObject("state");
                        if (st != null) applyRemoteState(st);
                        sendStateToPc();
                        break;
                    }
                    case "paired": {
                        String token = o.optString("token", "");
                        String name = o.optString("name", "PC");
                        String id = o.optString("id", t.id);
                        if (id == null || id.isEmpty()) {
                            Device d = deviceByIp(ip);
                            id = d != null ? d.id : "ip:" + ip;
                        }
                        // store full candidate list + the working IP
                        prefs.savePairing(id, token, name, ip,
                                IpCandidates.mergeOrdered(t.ips, parseIps(o)));
                        pcId = id; pcName = name;
                        onConnected(t);
                        hs.outcome = "ok"; hs.done.countDown();
                        sendStateToPc();
                        event("Paired with " + name + " via " + ip
                                + " (" + IpCandidates.viaLabel(ip) + ")", false);
                        break;
                    }
                    case "pair_fail":
                        hs.outcome = "pair_fail"; hs.done.countDown();
                        return;
                    case "state":
                        applyRemoteState(o);
                        break;
                    case "heartbeat":
                        break;
                    case "bye":
                        closeControl();
                        return;
                    default:
                        break;
                }
            }
        } catch (Exception ignored) {
        } finally {
            if (hs.outcome == null) hs.outcome = "closed";
            hs.done.countDown();
            if (controlSocket == s) closeControl();
        }
    }

    private void onConnected(Target t) {
        status = "connected";
        connectedSince = System.currentTimeMillis();
        suppressAuto = false;
        if (pcId != null && prefs.isPaired(pcId)) {
            prefs.touchPaired(pcName, t.ips);
        }
        micRestart = true;
        pushState(); pushDevices();
    }

    private synchronized void closeControl() {
        Socket s = controlSocket;
        controlSocket = null; controlOut = null;
        if (s != null) { try { s.close(); } catch (Exception ignored) {} }
        if (isConnected() || "connecting".equals(status)) {
            status = "searching";
            connectedSince = 0;
            latencyMs = -1;
        }
        pushState(); pushDevices();
    }

    private boolean sendControl(JSONObject o, boolean ignoreFail) {
        OutputStreamWriter w = controlOut;
        if (w == null) return ignoreFail;
        synchronized (controlWriteLock) {
            try {
                w.write(o.toString());
                w.write("\n");
                w.flush();
                return true;
            } catch (Exception e) {
                return ignoreFail;
            }
        }
    }

    private void applyRemoteState(JSONObject o) {
        // PC changed something: apply locally, echo to UI (not back on the wire).
        // Channel on/off changes from the PC are announced — a stale host
        // state silently killing the phone speaker/mic looks exactly like
        // "sound doesn't come" and must never be invisible.
        boolean micBefore = prefs.micOn(), speakerBefore = prefs.speakerOn();
        boolean speakerMutedBefore = prefs.speakerMuted();
        float volumeBefore = prefs.volume();
        if (o.has("mic")) prefs.putBool("mic_on", o.optBoolean("mic"));
        if (o.has("speaker")) prefs.putBool("speaker_on", o.optBoolean("speaker"));
        if (o.has("touchpad")) prefs.putBool("touchpad_on", o.optBoolean("touchpad"));
        if (o.has("muted")) prefs.putBool("muted", o.optBoolean("muted"));
        if (o.has("speaker_muted")) prefs.putBool("speaker_muted", o.optBoolean("speaker_muted"));
        if (o.has("ptt")) prefs.putBool("ptt_mode", o.optBoolean("ptt"));
        if (o.has("gain")) {
            double g = Math.max(0.01, o.optDouble("gain", 1));
            double remoteDb = 20 * Math.log10(g);
            // wire gain is clamped to 0..2 (+6dB); an echo of our own clamped
            // value must not clobber a higher local gain setting
            if (!(g >= 1.99 && prefs.gainDb() > 6.1)) {
                prefs.putFloat("gain_db", (float) remoteDb);
            }
        }
        if (o.has("volume")) prefs.putFloat("volume", (float) clamp(o.optDouble("volume"), 0, 1));
        if (o.has("sensitivity")) prefs.putFloat("sensitivity", (float) clamp(o.optDouble("sensitivity"), 0.2, 3));
        if (o.has("mode")) prefs.putString("mode", o.optString("mode", "low"));
        if (prefs.speakerOn() != speakerBefore) {
            event("PC turned the phone speaker channel "
                    + (prefs.speakerOn() ? "ON" : "OFF"), !prefs.speakerOn());
        }
        if (prefs.micOn() != micBefore) {
            event("PC turned the phone microphone channel "
                    + (prefs.micOn() ? "ON" : "OFF"), !prefs.micOn());
        }
        if (prefs.speakerMuted() != speakerMutedBefore) {
            event(prefs.speakerMuted()
                    ? "PC muted the phone speaker (tap the speaker icon to unmute)"
                    : "PC unmuted the phone speaker", prefs.speakerMuted());
        }
        if (volumeBefore > 0 && prefs.volume() <= 0) {
            event("PC set the phone speaker volume to 0", true);
        }
        pushState();
    }

    public void sendStateToPc() {
        if (!isConnected()) return;
        JSONObject o = new JSONObject();
        try {
            o.put("t", "state");
            o.put("mic", prefs.micOn());
            o.put("speaker", prefs.speakerOn());
            o.put("touchpad", prefs.touchpadOn());
            o.put("muted", prefs.muted());
            o.put("speaker_muted", prefs.speakerMuted());
            double gain = Math.pow(10, prefs.gainDb() / 20.0);
            o.put("gain", clamp(gain, 0, 2)); // protocol range 0..2
            o.put("volume", prefs.volume());
            o.put("sensitivity", prefs.sensitivity());
            o.put("mode", prefs.mode());
            o.put("ptt", prefs.pttMode());
            Integer b = batteryPct();
            o.put("battery", b != null ? b : JSONObject.NULL);
        } catch (Exception ignored) {}
        sendControl(o, false);
    }

    // ============================================================ user actions
    public void connectDevice(String id) {
        Device d = devices.get(id);
        suppressAuto = false;
        if (prefs.isPaired(id)) {
            // One-tap: fresh source IP first, then last working + stored
            // candidates. Works even when the PC is not currently seen
            // (greyed paired entry) by walking the stored list.
            Target t = new Target();
            t.ips = autoCandidates(d);
            t.id = id;
            t.name = d != null ? d.name : prefs.pairedName();
            t.pair = false; t.manual = true;
            connectGeneration++;
            manualTarget = t;
            closeControl();
            status = "connecting";
        } else if (d == null) {
            event("That device is no longer nearby", true);
            return;
        } else {
            event("Enter the 6-digit code shown on " + d.name, false);
            // UI opens the pair sheet for this device (handled in JS by id)
        }
        pushState();
    }

    /**
     * Pair via a single entered/displayed IP (manual form, nearby sheet):
     * entered IP first, then known candidates for that device merged after
     * it, so one bad address never dead-ends pairing.
     */
    public void pair(String ip, int port, String code, String expectedId) {
        List<String> known = new ArrayList<>();
        Device d = expectedId != null ? devices.get(expectedId) : deviceByIp(ip);
        if (d != null) known.addAll(d.candidates());
        if (expectedId != null && expectedId.equals(prefs.pairedId())) {
            known.addAll(prefs.pairedIps());
        } else if (ip != null && prefs.pairedIps().contains(ip)) {
            known.addAll(prefs.pairedIps());
        }
        pairCandidates(IpCandidates.enteredFirst(ip, known), port, code,
                expectedId != null ? expectedId : (d != null ? d.id : null));
    }

    /** Pair via an explicit ordered candidate list (QR "ips"). */
    public void pairCandidates(List<String> ips, int port, String code,
                               String expectedId) {
        Target t = new Target();
        // Keep the sender's order (QR list is already LAN-first; a nearby
        // sheet list leads with the proven source IP).
        List<String> clean = new ArrayList<>();
        if (ips != null) {
            for (String ip : ips) {
                if (ip != null && IpCandidates.isIpv4(ip.trim())
                        && !clean.contains(ip.trim())) {
                    clean.add(ip.trim());
                }
            }
        }
        t.ips = clean;
        t.port = port > 0 ? port : PORT_CONTROL;
        t.code = code; t.id = expectedId; t.pair = true; t.manual = true;
        Device d = expectedId != null ? devices.get(expectedId) : null;
        t.name = d != null ? d.name : null;
        suppressAuto = false;
        connectGeneration++;
        manualTarget = t;
        closeControl();
        status = "connecting"; pushState();
    }

    public void disconnectUser() {
        suppressAuto = true;
        manualTarget = null;
        connectGeneration++;
        sendControl(obj("t","bye"), true);
        closeControl();
        event("Disconnected — auto-reconnect paused until you tap Connect", false);
    }

    public void unpair() {
        disconnectUser();
        prefs.clearPairing();
        diagResults.clear();
        suppressAuto = false;
        pushState(); pushDevices();
        event("Pairing removed", false);
    }

    /**
     * Diagnostic probe: TCP-connect each candidate on the control port and
     * close immediately. Safe against the Windows host — a session is only
     * adopted after an authenticated pair/hello (verified in
     * lynvia_core.py _session_loop), so a bare connect+close cannot disturb
     * a live session, and unlike UDP ping it distinguishes "refused"
     * (PC reachable, host not running) from "timeout" (no answer).
     */
    public void testConnection() {
        if (diagTesting) return;
        List<String> candidates = diagCandidateIps();
        if (candidates.isEmpty()) {
            event("No PC paired yet — pair first, then test the connection.", true);
            return;
        }
        diagTesting = true;
        pushState();
        Thread th = new Thread(() -> {
            for (String ip : candidates) {
                if (!running) break;
                if (isConnected() && ip.equals(pcIp)) {
                    diagResults.put(ip, "reachable");
                } else {
                    Socket s = new Socket();
                    try {
                        s.connect(new InetSocketAddress(ip, PORT_CONTROL), 2000);
                        diagResults.put(ip, "reachable");
                    } catch (Exception e) {
                        diagResults.put(ip, classifyConnectError(e));
                    } finally {
                        try { s.close(); } catch (Exception ignored) {}
                    }
                }
                diagTestedAt = System.currentTimeMillis();
                pushState(); // results update live, one row at a time
            }
            diagTesting = false;
            diagTestedAt = System.currentTimeMillis();
            pushState();
        }, "lynvia-diag");
        th.setDaemon(true);
        th.start();
    }

    // ---- candidate helpers ----
    /** Stored paired candidates (ordered), last working included. */
    private List<String> pairedCandidates() {
        return prefs.pairedIps();
    }

    /**
     * Auto-reconnect / one-tap order: fresh discovery SOURCE ip first (when
     * the PC was just heard from), then last working IP, then the rest of
     * the stored/announced candidates LAN-first. Falls through to
     * Tailscale automatically when LAN does not answer.
     */
    private List<String> autoCandidates(Device d) {
        List<String> rest = new ArrayList<>();
        if (prefs.pairedIp() != null) rest.add(prefs.pairedIp());
        rest.addAll(prefs.pairedIps());
        if (d != null) rest.addAll(d.ips);
        if (d != null && d.sourceIp != null) {
            return IpCandidates.sourceFirst(d.sourceIp, rest);
        }
        return IpCandidates.order(rest);
    }

    /**
     * Diagnostic rows: source IP (when the paired PC was just heard from)
     * first and marked as such, then announced/stored candidates.
     */
    private List<String> diagCandidateIps() {
        Device d = prefs.pairedId() != null ? devices.get(prefs.pairedId()) : null;
        List<String> rest = new ArrayList<>(prefs.pairedIps());
        if (d != null) rest.addAll(d.ips);
        if (pcIp != null) rest.add(pcIp);
        if (d != null && d.sourceIp != null
                && System.currentTimeMillis() - d.lastSeen < 4000) {
            return IpCandidates.sourceFirst(d.sourceIp, rest);
        }
        return IpCandidates.order(rest);
    }

    private String diagOrigin(String ip) {
        Device d = prefs.pairedId() != null ? devices.get(prefs.pairedId()) : null;
        if (d != null && ip.equals(d.sourceIp)
                && System.currentTimeMillis() - d.lastSeen < 4000) {
            return "source";
        }
        if (d != null && d.ips.contains(ip)) return "announced";
        return "stored";
    }

    /** Parse "ips":[...] from an announce/reply, falling back to "ip". */
    static List<String> parseIps(JSONObject o) {
        List<String> out = new ArrayList<>();
        JSONArray arr = o.optJSONArray("ips");
        if (arr != null) {
            for (int i = 0; i < arr.length(); i++) {
                String ip = arr.optString(i, "").trim();
                if (IpCandidates.isIpv4(ip) && !out.contains(ip)) out.add(ip);
            }
        }
        String single = o.optString("ip", "").trim();
        if (IpCandidates.isIpv4(single) && !out.contains(single)) out.add(single);
        return out;
    }

    public void setPttHeld(boolean held) { pttHeld = held; }

    public void settingChanged() {
        sendStateToPc();
        pushState();
    }

    public void audioSettingsChanged() {
        micRestart = true;
        settingChanged();
    }

    // ============================================================ input + ping
    public void sendInput(JSONObject o) {
        if (!prefs.touchpadOn() && !"ping".equals(o.optString("t"))) return;
        String ip = pcIp != null ? pcIp : prefs.pairedIp();
        if (ip == null) return;
        sendInputRaw(ip, o);
    }

    private void sendInputRaw(String ip, JSONObject o) {
        try {
            if (inputSocket == null || inputSocket.isClosed()) {
                inputSocket = new DatagramSocket();
                inputSocket.setBroadcast(true);
            }
            byte[] data = o.toString().getBytes(StandardCharsets.UTF_8);
            inputSocket.send(new DatagramPacket(data, data.length,
                    InetAddress.getByName(ip), PORT_INPUT));
        } catch (Exception ignored) {}
    }

    private void pongLoop() {
        byte[] buf = new byte[1024];
        while (running) {
            try {
                if (inputSocket == null || inputSocket.isClosed()) { sleep(300); continue; }
                DatagramPacket p = new DatagramPacket(buf, buf.length);
                inputSocket.receive(p);
                JSONObject o = new JSONObject(new String(
                        p.getData(), 0, p.getLength(), StandardCharsets.UTF_8));
                if ("pong".equals(o.optString("t"))) {
                    long rtt = System.currentTimeMillis() - o.optLong("ts");
                    String from = p.getAddress().getHostAddress();
                    for (Device d : devices.values()) {
                        if (from.equals(d.sourceIp) || from.equals(d.ip)
                                || d.ips.contains(from)) {
                            d.latency = (int) Math.max(0, rtt);
                        }
                    }
                    if (from.equals(pcIp)) { latencyMs = (int) Math.max(0, rtt); pushStateThrottled(); }
                    pushDevicesThrottled();
                }
            } catch (Exception e) {
                if (running) sleep(200);
            }
        }
    }

    // ============================================================ microphone
    private boolean audibleMic() {
        return prefs.micOn() && !prefs.muted() && (!prefs.pttMode() || pttHeld);
    }

    /**
     * Full-duplex design (v1.0.2): the mic and the PC-sound speaker run at
     * the same time, independently — neither loop looks at the other's
     * toggle. Playback stays on the MEDIA stream (loudspeaker at media
     * volume) and capture deliberately does NOT use VOICE_COMMUNICATION:
     * on Samsung devices that source engages the call audio path, which
     * can drag playback to the earpiece / a Bluetooth SCO link at call
     * volume ("sound doesn't come" while the mic is on). We never set
     * MODE_IN_COMMUNICATION either, so no earpiece/SCO routing is engaged
     * by Lynvia. Echo/noise/AGC are attached as explicit effects instead.
     * With "Phone speaker & mic" on (default) both streams are pinned to
     * the built-in speaker/mic via setPreferredDevice, so a connected
     * Bluetooth headset cannot silently steal either direction.
     */
    private void micLoop() {
        AudioRecord rec = null;
        AcousticEchoCanceler aec = null;
        NoiseSuppressor ns = null;
        AutomaticGainControl agc = null;
        long seq = 0;
        int frameCount = 0;
        int readErrors = 0;
        boolean appliedForce = false;
        long lastRouteApply = 0;
        try {
            while (running) {
                boolean permitted = ctx.checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                        == PackageManager.PERMISSION_GRANTED;
                boolean want = prefs.micOn() && (isConnected() || uiVisible) && permitted;
                if (!want || micRestart) {
                    if (rec != null) {
                        try { rec.stop(); } catch (Exception ignored) {}
                        rec.release(); rec = null; currentRec = null;
                        if (aec != null) { aec.release(); aec = null; }
                        if (ns != null) { ns.release(); ns = null; }
                        if (agc != null) { agc.release(); agc = null; }
                    }
                    micRestart = false;
                    micActive = false;
                    if (!want) {
                        micLevel = 0;
                        micError = !permitted ? "Microphone permission not granted"
                                : !prefs.micOn() ? "Mic channel is off"
                                : "Waiting for PC connection";
                        sleep(250); continue;
                    }
                }
                if (rec == null) {
                    rec = createRecorder();
                    if (rec == null) { sleep(1000); continue; }
                    currentRec = rec;
                    readErrors = 0;
                    micLastNonZeroAt = System.currentTimeMillis();
                    int session = rec.getAudioSessionId();
                    // each effect independently: one failing must not
                    // prevent the others from attaching
                    StringBuilder fx = new StringBuilder();
                    try {
                        if (AcousticEchoCanceler.isAvailable()) {
                            aec = AcousticEchoCanceler.create(session);
                            if (aec != null) aec.setEnabled(prefs.echo());
                        }
                    } catch (Exception ignored) { aec = null; }
                    fx.append("echo ").append(aec == null ? "unavailable"
                            : prefs.echo() ? "on" : "off");
                    try {
                        if (NoiseSuppressor.isAvailable()) {
                            ns = NoiseSuppressor.create(session);
                            if (ns != null) ns.setEnabled(prefs.noise());
                        }
                    } catch (Exception ignored) { ns = null; }
                    fx.append(" · noise ").append(ns == null ? "unavailable"
                            : prefs.noise() ? "on" : "off");
                    try {
                        if (AutomaticGainControl.isAvailable()) {
                            agc = AutomaticGainControl.create(session);
                            if (agc != null) agc.setEnabled(prefs.agc());
                        }
                    } catch (Exception ignored) { agc = null; }
                    fx.append(" · auto-gain ").append(agc == null ? "unavailable"
                            : prefs.agc() ? "on" : "off");
                    effectsStatus = fx.toString();
                    appliedForce = prefs.forcePhoneAudio();
                    applyMicPreferredDevice(rec);
                    lastRouteApply = System.currentTimeMillis();
                    micActive = true;
                    micError = null;
                }
                // re-pin route when the setting flips or a BT headset
                // connects mid-session (checked every 2 s, not per frame)
                long nowMs = System.currentTimeMillis();
                if (appliedForce != prefs.forcePhoneAudio()
                        || nowMs - lastRouteApply > 2000) {
                    appliedForce = prefs.forcePhoneAudio();
                    applyMicPreferredDevice(rec);
                    lastRouteApply = nowMs;
                }

                int frameSamples = "quality".equals(prefs.mode()) ? 960 : 480;
                short[] pcm = new short[frameSamples];
                int read = rec.read(pcm, 0, frameSamples);
                if (read <= 0) {
                    // ERROR / ERROR_INVALID_OPERATION (route change, mic
                    // taken by a call, permission revoked): recreate the
                    // recorder instead of spinning on a dead one forever
                    if (++readErrors >= 30) {
                        micError = "Microphone stopped (error " + read
                                + ") — restarting it";
                        micRestart = true;
                        readErrors = 0;
                    }
                    sleep(10); continue;
                }
                readErrors = 0;
                micFramesRead++;

                double gain = Math.pow(10, prefs.gainDb() / 20.0);
                boolean audible = audibleMic();
                double sumSq = 0;
                boolean anyNonZero = false;
                byte[] payload = new byte[read * 2];
                for (int i = 0; i < read; i++) {
                    if (pcm[i] != 0) anyNonZero = true;
                    double v = audible ? pcm[i] * gain : 0;
                    // soft clip so high gain does not wrap
                    if (v > 32767) v = 32767 - (v - 32767) * 0.1;
                    if (v < -32768) v = -32768 - (v + 32768) * 0.1;
                    short s = (short) clamp(v, -32768, 32767);
                    double n = s / 32768.0;
                    sumSq += n * n;
                    payload[i * 2] = (byte) (s & 0xff);
                    payload[i * 2 + 1] = (byte) ((s >> 8) & 0xff);
                }
                if (anyNonZero) micLastNonZeroAt = System.currentTimeMillis();
                micLevel = audible ? clamp(Math.sqrt(sumSq / read) * 2.4, 0, 1) : 0;

                frameCount++;
                boolean send = isConnected() && pcIp != null
                        && (audible || frameCount % 10 == 0); // mute/PTT: silence at 10Hz
                if (send) {
                    byte[] pkt = audioPacket(1, seq++, payload);
                    try {
                        if (micSocket == null || micSocket.isClosed()) micSocket = new DatagramSocket();
                        micSocket.send(new DatagramPacket(pkt, pkt.length,
                                InetAddress.getByName(pcIp), PORT_MIC));
                        micFramesSent++;
                        micLastSentAt = System.currentTimeMillis();
                    } catch (Exception e) {
                        micSendErrors++;
                        micError = "Could not send mic audio to the PC";
                    }
                }
            }
        } finally {
            micActive = false; currentRec = null;
            if (rec != null) { try { rec.stop(); } catch (Exception ignored) {} rec.release(); }
            if (aec != null) aec.release();
            if (ns != null) ns.release();
            if (agc != null) agc.release();
        }
    }

    /**
     * Create + start a recorder, trying capture sources in order.
     * VOICE_RECOGNITION first (processed voice, no call-path routing),
     * then plain MIC, then VOICE_COMMUNICATION only as a last resort.
     * Returns null (with micError set) if every source fails.
     */
    private AudioRecord createRecorder() {
        int[] sources = {MediaRecorder.AudioSource.VOICE_RECOGNITION,
                MediaRecorder.AudioSource.MIC,
                MediaRecorder.AudioSource.VOICE_COMMUNICATION};
        String[] names = {"voice recognition", "microphone", "voice communication"};
        int minBuf = AudioRecord.getMinBufferSize(SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
        int bufSize = Math.max(minBuf, SAMPLE_RATE / 5 * 2);
        for (int i = 0; i < sources.length; i++) {
            AudioRecord rec = null;
            try {
                rec = new AudioRecord.Builder()
                        .setAudioSource(sources[i])
                        .setAudioFormat(new AudioFormat.Builder()
                                .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                                .setSampleRate(SAMPLE_RATE)
                                .setChannelMask(AudioFormat.CHANNEL_IN_MONO)
                                .build())
                        .setBufferSizeInBytes(bufSize)
                        .build();
                if (rec.getState() != AudioRecord.STATE_INITIALIZED) {
                    rec.release(); continue;
                }
                rec.startRecording();
                if (rec.getRecordingState() != AudioRecord.RECORDSTATE_RECORDING) {
                    try { rec.stop(); } catch (Exception ignored) {}
                    rec.release(); continue;
                }
                micSourceName = names[i];
                return rec;
            } catch (Exception e) {
                if (rec != null) { try { rec.release(); } catch (Exception ignored) {} }
            }
        }
        micSourceName = null;
        micError = "Microphone could not start — another app or a call may be using it";
        return null;
    }

    static byte[] audioPacket(int stream, long seq, byte[] payload) {
        byte[] pkt = new byte[12 + payload.length];
        pkt[0] = 'L'; pkt[1] = 'Y'; pkt[2] = (byte) stream; pkt[3] = 0;
        pkt[4] = (byte) (seq >> 24); pkt[5] = (byte) (seq >> 16);
        pkt[6] = (byte) (seq >> 8);  pkt[7] = (byte) seq;
        long ts = SystemClock.elapsedRealtime() & 0xffffffffL;
        pkt[8] = (byte) (ts >> 24); pkt[9] = (byte) (ts >> 16);
        pkt[10] = (byte) (ts >> 8); pkt[11] = (byte) ts;
        System.arraycopy(payload, 0, pkt, 12, payload.length);
        return pkt;
    }

    // ============================================================ speaker
    private final TreeMap<Long, byte[]> jitter = new TreeMap<>();
    private volatile long speakerExpectedSeq = -1;
    private volatile long jitterFirstQueuedAt = 0;

    private void speakerReceiveLoop() throws Exception {
        try { speakerReceiveLoopInner(); }
        catch (Exception e) {
            try { if (speakerSocket != null) speakerSocket.close(); } catch (Exception ignored) {}
            speakerSocket = null;
            throw e;
        }
    }
    private void speakerReceiveLoopInner() throws Exception {
        if (speakerSocket == null || speakerSocket.isClosed()) {
            speakerSocket = new DatagramSocket(null);
            speakerSocket.setReuseAddress(true);
            speakerSocket.bind(new InetSocketAddress(PORT_SPEAKER));
            try { speakerSocket.setReceiveBufferSize(256 * 1024); } catch (Exception ignored) {}
        }
        byte[] buf = new byte[8192];
        while (running) {
            DatagramPacket p = new DatagramPacket(buf, buf.length);
            speakerSocket.receive(p);
            if (p.getLength() <= 12) continue;
            byte[] d = p.getData();
            if (d[0] != 'L' || d[1] != 'Y' || d[2] != 2) continue;
            // count every valid PC-sound packet even when the channel is
            // off, so the UI can say "PC is sending, channel is off"
            speakerFramesRx++;
            speakerLastRxAt = System.currentTimeMillis();
            speakerFromIp = p.getAddress() != null
                    ? p.getAddress().getHostAddress() : null;
            if (!prefs.speakerOn()) { speakerRxWhileOff++; continue; }
            long seq = ((d[4] & 0xffL) << 24) | ((d[5] & 0xffL) << 16)
                     | ((d[6] & 0xffL) << 8) | (d[7] & 0xffL);
            byte[] payload = new byte[p.getLength() - 12];
            System.arraycopy(d, 12, payload, 0, payload.length);
            synchronized (jitter) {
                if (AudioLogic.isSeqRestart(speakerExpectedSeq, seq)) {
                    // host restarted its stream: resync instead of
                    // dropping the whole new stream as "late"
                    jitter.clear();
                    speakerExpectedSeq = -1;
                    speakerPrimed = false;
                } else if (AudioLogic.isLate(speakerExpectedSeq, seq)) {
                    speakerDroppedLate++;
                    continue;
                }
                if (jitter.isEmpty()) {
                    jitterFirstQueuedAt = System.currentTimeMillis();
                }
                jitter.put(seq, payload);
                while (jitter.size() > 100) jitter.pollFirstEntry();
            }
        }
    }

    private void speakerPlayoutLoop() {
        AudioTrack track = null;
        int gapFrames = 0;
        boolean appliedForce = false;
        long lastRouteApply = 0;
        try {
            while (running) {
                boolean want = prefs.speakerOn() && isConnected()
                        && (prefs.screenOffPlay() || uiVisible);
                if (!want) {
                    if (track != null) {
                        try { track.stop(); } catch (Exception ignored) {}
                        track.release(); track = null; currentTrack = null;
                    }
                    synchronized (jitter) { jitter.clear(); }
                    speakerExpectedSeq = -1; speakerPrimed = false;
                    speakerLevel = 0; speakerActive = false; jitterBufferedMs = 0;
                    speakerError = !prefs.speakerOn() ? "Speaker channel is off"
                            : !isConnected() ? "Waiting for PC connection"
                            : "Paused in background — turn on “Play with screen off”";
                    sleep(250);
                    continue;
                }
                if (track == null) {
                    track = createTrack();
                    if (track == null) { sleep(1000); continue; }
                    currentTrack = track;
                    appliedForce = prefs.forcePhoneAudio();
                    applySpeakerPreferredDevice(track);
                    lastRouteApply = System.currentTimeMillis();
                    speakerActive = true;
                    speakerError = null;
                }
                long nowMs = System.currentTimeMillis();
                if (appliedForce != prefs.forcePhoneAudio()
                        || nowMs - lastRouteApply > 2000) {
                    appliedForce = prefs.forcePhoneAudio();
                    applySpeakerPreferredDevice(track);
                    lastRouteApply = nowMs;
                }

                int targetMs = "quality".equals(prefs.mode()) ? 120 : 30;
                byte[] frame = null;
                synchronized (jitter) {
                    if (!jitter.isEmpty()) {
                        long first = jitter.firstKey();
                        int frameMs = AudioLogic.frameMs(jitter.get(first).length);
                        int bufferedMs = jitter.size() * frameMs;
                        jitterBufferedMs = bufferedMs;
                        if (!speakerPrimed && AudioLogic.shouldPrime(bufferedMs,
                                targetMs, nowMs - jitterFirstQueuedAt)) {
                            speakerPrimed = true;
                            speakerExpectedSeq = first;
                        }
                        if (speakerPrimed) {
                            // drop frames that are far behind (latency guard)
                            while (!jitter.isEmpty()
                                    && jitter.size() * frameMs > targetMs * 3) {
                                jitter.pollFirstEntry();
                                speakerExpectedSeq = jitter.isEmpty() ? -1 : jitter.firstKey();
                            }
                            frame = jitter.remove(speakerExpectedSeq);
                            if (frame != null) { speakerExpectedSeq++; gapFrames = 0; }
                        }
                    } else {
                        jitterBufferedMs = 0;
                    }
                }
                if (frame == null) {
                    speakerLevel = 0;
                    boolean laterFrames;
                    synchronized (jitter) { laterFrames = speakerPrimed && !jitter.isEmpty(); }
                    if (laterFrames) {
                        // a seq is missing but later audio exists: wait briefly,
                        // then conceal one 10ms frame and move on (paced by write)
                        if (++gapFrames >= 3) {
                            gapFrames = 0;
                            speakerExpectedSeq++;
                            speakerGaps++;
                            if (track.write(new byte[1920], 0, 1920) < 0) {
                                track = restartTrack(track);
                            }
                        } else {
                            sleep(4);
                        }
                    } else {
                        // no audio arriving: underrun is silence; do not queue
                        // silence ahead of real audio (that would add latency)
                        if (speakerPrimed && ++gapFrames > 60) {
                            speakerPrimed = false; speakerExpectedSeq = -1; gapFrames = 0;
                            synchronized (jitter) { jitter.clear(); }
                        }
                        sleep(8);
                    }
                    continue;
                }
                gapFrames = 0;
                // apply volume; measure the level BEFORE volume so the
                // meter honestly shows "PC is sending" even at volume 0.
                // Speaker-icon mute = zero gain only: packets, jitter and
                // the track keep running, volume setting is untouched.
                float vol = prefs.speakerMuted() ? 0f : prefs.volume();
                double sumSq = 0; int samples = frame.length / 2;
                for (int i = 0; i < samples; i++) {
                    short s = (short) ((frame[i * 2] & 0xff) | (frame[i * 2 + 1] << 8));
                    double n = s / 32768.0;
                    sumSq += n * n;
                    int v = Math.round(s * vol);
                    v = (int) clamp(v, -32768, 32767);
                    frame[i * 2] = (byte) (v & 0xff);
                    frame[i * 2 + 1] = (byte) ((v >> 8) & 0xff);
                }
                speakerLevel = clamp(Math.sqrt(sumSq / Math.max(1, samples)) * 2.4, 0, 1);
                int written = track.write(frame, 0, frame.length);
                if (written < 0) {
                    // dead output (route/device failure): never keep
                    // consuming frames into silence — rebuild the track
                    speakerError = "Speaker output failed (error " + written
                            + ") — restarting it";
                    track = restartTrack(track);
                } else {
                    speakerFramesPlayed++;
                }
            }
        } finally {
            speakerActive = false; currentTrack = null;
            if (track != null) { try { track.stop(); } catch (Exception ignored) {} track.release(); }
        }
    }

    /** Release a failed track and reset playout; loop recreates it. */
    private AudioTrack restartTrack(AudioTrack track) {
        try { track.stop(); } catch (Exception ignored) {}
        try { track.release(); } catch (Exception ignored) {}
        currentTrack = null;
        speakerActive = false;
        speakerPrimed = false;
        speakerExpectedSeq = -1;
        synchronized (jitter) { jitter.clear(); }
        sleep(300);
        return null;
    }

    /**
     * Create + start the PC-sound track: MEDIA usage / MUSIC content so it
     * plays on the loudspeaker at media volume (never the earpiece call
     * path), stereo 48 kHz per protocol. State is verified — an
     * uninitialised track must surface as an error, not silent frame-eating.
     */
    private AudioTrack createTrack() {
        int minBuf = AudioTrack.getMinBufferSize(SAMPLE_RATE,
                AudioFormat.CHANNEL_OUT_STEREO, AudioFormat.ENCODING_PCM_16BIT);
        try {
            AudioTrack track = new AudioTrack.Builder()
                    .setAudioAttributes(new AudioAttributes.Builder()
                            .setUsage(AudioAttributes.USAGE_MEDIA)
                            .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
                            .build())
                    .setAudioFormat(new AudioFormat.Builder()
                            .setSampleRate(SAMPLE_RATE)
                            .setChannelMask(AudioFormat.CHANNEL_OUT_STEREO)
                            .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                            .build())
                    .setBufferSizeInBytes(Math.max(minBuf * 2, 1920 * 8))
                    .setTransferMode(AudioTrack.MODE_STREAM)
                    .build();
            if (track.getState() != AudioTrack.STATE_INITIALIZED) {
                track.release();
                speakerError = "Speaker output could not start";
                return null;
            }
            track.setVolume(1.0f); // user volume is applied to the PCM
            track.play();
            if (track.getPlayState() != AudioTrack.PLAYSTATE_PLAYING) {
                try { track.stop(); } catch (Exception ignored) {}
                track.release();
                speakerError = "Speaker output could not start playing";
                return null;
            }
            return track;
        } catch (Exception e) {
            speakerError = "Speaker output could not start";
            return null;
        }
    }

    // ============================================================ audio route / focus
    private AudioDeviceInfo findDevice(int flags, int type) {
        if (audioManager == null) return null;
        try {
            for (AudioDeviceInfo d : audioManager.getDevices(flags)) {
                if (d.getType() == type) return d;
            }
        } catch (Exception ignored) {}
        return null;
    }

    /** Pin PC sound to the phone loudspeaker (or release to system route). */
    private void applySpeakerPreferredDevice(AudioTrack track) {
        try {
            if (prefs.forcePhoneAudio()) {
                AudioDeviceInfo speaker = findDevice(
                        AudioManager.GET_DEVICES_OUTPUTS,
                        AudioDeviceInfo.TYPE_BUILTIN_SPEAKER);
                if (speaker != null) track.setPreferredDevice(speaker);
            } else {
                track.setPreferredDevice(null);
            }
        } catch (Exception ignored) {}
    }

    /** Pin capture to the phone mic (or release to system route). API 28+. */
    private void applyMicPreferredDevice(AudioRecord rec) {
        if (Build.VERSION.SDK_INT < 28) return;
        try {
            if (prefs.forcePhoneAudio()) {
                AudioDeviceInfo mic = findDevice(
                        AudioManager.GET_DEVICES_INPUTS,
                        AudioDeviceInfo.TYPE_BUILTIN_MIC);
                if (mic != null) rec.setPreferredDevice(mic);
            } else {
                rec.setPreferredDevice(null);
            }
        } catch (Exception ignored) {}
    }

    private static String routeLabel(AudioDeviceInfo d) {
        if (d == null) return "—";
        CharSequence pn = d.getProductName();
        String name = pn != null ? pn.toString().trim() : "";
        switch (d.getType()) {
            case AudioDeviceInfo.TYPE_BUILTIN_SPEAKER: return "Phone loudspeaker";
            case AudioDeviceInfo.TYPE_BUILTIN_EARPIECE: return "Earpiece (built-in)";
            case AudioDeviceInfo.TYPE_BUILTIN_MIC: return "Phone microphone";
            case AudioDeviceInfo.TYPE_BLUETOOTH_A2DP:
                return "Bluetooth" + (name.isEmpty() ? "" : " · " + name);
            case AudioDeviceInfo.TYPE_BLUETOOTH_SCO:
                return "Bluetooth headset (call)" + (name.isEmpty() ? "" : " · " + name);
            case AudioDeviceInfo.TYPE_BLE_HEADSET:
            case AudioDeviceInfo.TYPE_BLE_SPEAKER:
                return "Bluetooth LE" + (name.isEmpty() ? "" : " · " + name);
            case AudioDeviceInfo.TYPE_WIRED_HEADSET:
            case AudioDeviceInfo.TYPE_WIRED_HEADPHONES: return "Wired headset";
            case AudioDeviceInfo.TYPE_USB_HEADSET:
            case AudioDeviceInfo.TYPE_USB_DEVICE: return "USB audio";
            default: return name.isEmpty() ? "Audio device" : name;
        }
    }

    private String audioModeLabel() {
        if (audioManager == null) return "unknown";
        try {
            switch (audioManager.getMode()) {
                case AudioManager.MODE_NORMAL: return "normal";
                case AudioManager.MODE_IN_COMMUNICATION: return "in communication (call app)";
                case AudioManager.MODE_IN_CALL: return "in call";
                case AudioManager.MODE_RINGTONE: return "ringtone";
                default: return "other";
            }
        } catch (Exception e) { return "unknown"; }
    }

    /** 1 Hz from the manager loop: routes, Bluetooth presence, focus. */
    private void updateAudioDiag() {
        try {
            AudioTrack t = currentTrack;
            speakerRoute = t != null ? routeLabel(t.getRoutedDevice()) : "—";
        } catch (Exception ignored) { speakerRoute = "—"; }
        try {
            AudioRecord r = currentRec;
            micRoute = (r != null && Build.VERSION.SDK_INT >= 28)
                    ? routeLabel(r.getRoutedDevice()) : "—";
        } catch (Exception ignored) { micRoute = "—"; }
        String bt = null;
        if (audioManager != null) {
            try {
                for (AudioDeviceInfo d
                        : audioManager.getDevices(AudioManager.GET_DEVICES_OUTPUTS)) {
                    int type = d.getType();
                    if (type == AudioDeviceInfo.TYPE_BLUETOOTH_A2DP
                            || type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO
                            || type == AudioDeviceInfo.TYPE_BLE_HEADSET
                            || type == AudioDeviceInfo.TYPE_BLE_SPEAKER) {
                        bt = routeLabel(d);
                        break;
                    }
                }
            } catch (Exception ignored) {}
        }
        btOutput = bt;
        updateFocus();
    }

    /**
     * Hold media audio focus only while PC sound is actually arriving, so
     * other apps pause/duck for it and resume when it stops. Focus loss
     * (e.g. a phone call) is shown in the UI, never silent.
     */
    private void updateFocus() {
        boolean want = isConnected() && prefs.speakerOn()
                && speakerLastRxAt > 0
                && System.currentTimeMillis() - speakerLastRxAt < 10000;
        if (want && !focusHeld) requestFocus();
        else if (!want && focusHeld) abandonFocus();
    }

    private void requestFocus() {
        if (audioManager == null) return;
        try {
            if (focusRequest == null) {
                focusRequest = new AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN)
                        .setAudioAttributes(new AudioAttributes.Builder()
                                .setUsage(AudioAttributes.USAGE_MEDIA)
                                .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
                                .build())
                        .setWillPauseWhenDucked(false)
                        .setAcceptsDelayedFocusGain(true)
                        .setOnAudioFocusChangeListener(change -> {
                            if (change == AudioManager.AUDIOFOCUS_GAIN) {
                                focusHeld = true; focusStatus = "held";
                            } else if (change == AudioManager.AUDIOFOCUS_LOSS) {
                                focusHeld = false;
                                focusStatus = "lost — another app or a call took audio";
                            } else if (change == AudioManager.AUDIOFOCUS_LOSS_TRANSIENT
                                    || change == AudioManager.AUDIOFOCUS_LOSS_TRANSIENT_CAN_DUCK) {
                                focusStatus = "paused by another app";
                            }
                            pushState();
                        }, new Handler(Looper.getMainLooper()))
                        .build();
            }
            int result = audioManager.requestAudioFocus(focusRequest);
            if (result == AudioManager.AUDIOFOCUS_REQUEST_GRANTED) {
                focusHeld = true; focusStatus = "held";
            } else if (result == AudioManager.AUDIOFOCUS_REQUEST_DELAYED) {
                focusStatus = "waiting — another app has audio";
            } else {
                focusHeld = false;
                focusStatus = "refused — another app or a call has audio";
            }
        } catch (Exception ignored) {}
    }

    private void abandonFocus() {
        if (audioManager != null && focusRequest != null && focusHeld) {
            try { audioManager.abandonAudioFocusRequest(focusRequest); }
            catch (Exception ignored) {}
        }
        focusHeld = false;
        if (!"lost — another app or a call took audio".equals(focusStatus)) {
            focusStatus = "not requested";
        }
    }

    private JSONObject audioDiagJson() throws Exception {
        long now = System.currentTimeMillis();
        JSONObject a = new JSONObject();
        a.put("micActive", micActive);
        a.put("micFramesSent", micFramesSent);
        a.put("micFramesRead", micFramesRead);
        a.put("micLastSentAgoMs", micLastSentAt > 0 ? now - micLastSentAt : -1);
        a.put("micSendErrors", micSendErrors);
        a.put("micSilentMs", micActive && audibleMic() && micLastNonZeroAt > 0
                ? now - micLastNonZeroAt : 0);
        a.put("micError", micError != null ? micError : JSONObject.NULL);
        a.put("micSource", micSourceName != null ? micSourceName : JSONObject.NULL);
        a.put("micRoute", micRoute);
        a.put("effects", effectsStatus);
        a.put("speakerActive", speakerActive);
        a.put("speakerFramesRx", speakerFramesRx);
        a.put("speakerFramesPlayed", speakerFramesPlayed);
        a.put("speakerLastRxAgoMs", speakerLastRxAt > 0 ? now - speakerLastRxAt : -1);
        a.put("speakerRxWhileOff", speakerRxWhileOff);
        a.put("speakerGaps", speakerGaps);
        a.put("speakerDroppedLate", speakerDroppedLate);
        a.put("speakerError", speakerError != null ? speakerError : JSONObject.NULL);
        a.put("speakerFromIp", speakerFromIp != null ? speakerFromIp : JSONObject.NULL);
        a.put("speakerRoute", speakerRoute);
        a.put("speakerPrimed", speakerPrimed);
        a.put("jitterMs", jitterBufferedMs);
        a.put("btOutput", btOutput != null ? btOutput : JSONObject.NULL);
        a.put("audioMode", audioModeLabel());
        a.put("focus", focusStatus);
        if (audioManager != null) {
            a.put("mediaVolume", audioManager.getStreamVolume(AudioManager.STREAM_MUSIC));
            a.put("mediaVolumeMax",
                    audioManager.getStreamMaxVolume(AudioManager.STREAM_MUSIC));
        } else {
            a.put("mediaVolume", -1); a.put("mediaVolumeMax", -1);
        }
        return a;
    }

    // ============================================================ JSON for UI
    public String stateJson() {
        JSONObject o = new JSONObject();
        try {
            o.put("status", status);
            o.put("connected", isConnected());
            o.put("pcName", pcName != null ? pcName
                    : (prefs.pairedName() != null ? prefs.pairedName() : JSONObject.NULL));
            o.put("pcIp", pcIp != null ? pcIp : JSONObject.NULL);
            o.put("pcVia", pcIp != null ? IpCandidates.viaLabel(pcIp) : JSONObject.NULL);
            o.put("latency", latencyMs);
            o.put("connectedSince", connectedSince);
            o.put("micOn", prefs.micOn());
            o.put("speakerOn", prefs.speakerOn());
            o.put("touchpadOn", prefs.touchpadOn());
            o.put("muted", prefs.muted());
            o.put("speakerMuted", prefs.speakerMuted());
            o.put("pttMode", prefs.pttMode());
            o.put("gainDb", prefs.gainDb());
            o.put("volume", prefs.volume());
            o.put("sensitivity", prefs.sensitivity());
            o.put("mode", prefs.mode());
            o.put("noise", prefs.noise());
            o.put("echo", prefs.echo());
            o.put("agc", prefs.agc());
            o.put("autoConnect", prefs.autoConnect());
            o.put("screenOffPlay", prefs.screenOffPlay());
            o.put("deviceName", prefs.deviceName());
            List<String> myIps = localIps();
            o.put("myIp", myIps.isEmpty() ? JSONObject.NULL : myIps.get(0));
            o.put("myIps", new JSONArray(myIps));
            o.put("myVia", myIps.isEmpty() ? JSONObject.NULL
                    : IpCandidates.viaLabel(myIps.get(0)));
            Integer b = batteryPct();
            o.put("battery", b != null ? b : JSONObject.NULL);
            o.put("paired", prefs.pairedToken() != null);
            o.put("pairedName", prefs.pairedName() != null ? prefs.pairedName() : JSONObject.NULL);
            o.put("pairedIp", prefs.pairedIp() != null ? prefs.pairedIp() : JSONObject.NULL);
            o.put("pairedIps", new JSONArray(prefs.pairedIps()));
            o.put("forcePhoneAudio", prefs.forcePhoneAudio());
            o.put("audio", audioDiagJson());
            o.put("diag", diagJson());
            o.put("suppressAuto", suppressAuto);
            o.put("micPermission", ctx.checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                    == PackageManager.PERMISSION_GRANTED);
            o.put("batteryExempt", isBatteryExempt());
            o.put("version", "1.0.3");
        } catch (Exception ignored) {}
        return o.toString();
    }

    /** Connection diagnostic card state (Settings page). */
    private JSONObject diagJson() throws Exception {
        JSONObject diag = new JSONObject();
        boolean paired = prefs.pairedToken() != null;
        diag.put("paired", paired);
        diag.put("pcName", prefs.pairedName() != null ? prefs.pairedName()
                : (pcName != null ? pcName : JSONObject.NULL));
        diag.put("connected", isConnected());
        diag.put("connectedVia", isConnected() && pcIp != null ? pcIp : JSONObject.NULL);
        diag.put("connectedViaLabel", isConnected() && pcIp != null
                ? IpCandidates.viaLabel(pcIp) : JSONObject.NULL);
        diag.put("testing", diagTesting);
        diag.put("testedAt", diagTestedAt);
        JSONArray candidates = new JSONArray();
        if (paired) {
            for (String ip : diagCandidateIps()) {
                JSONObject c = new JSONObject();
                c.put("ip", ip);
                c.put("via", IpCandidates.viaLabel(ip));
                // "source" = announce packet actually arrived from here;
                // "announced" = PC listed it; "stored" = from pairing.
                c.put("origin", diagOrigin(ip));
                String result = diagResults.get(ip);
                if (isConnected() && ip.equals(pcIp)) result = "connected";
                c.put("result", result != null ? result : "not_tried");
                candidates.put(c);
            }
        }
        diag.put("candidates", candidates);
        return diag;
    }

    public String devicesJson() {
        JSONArray arr = new JSONArray();
        long now = System.currentTimeMillis();
        boolean pairedListed = false;
        for (Device d : devices.values()) {
            boolean online = now - d.lastSeen < 4000;
            boolean paired = prefs.isPaired(d.id);
            boolean connected = isConnected() && d.id.equals(pcId);
            // Connected PC entry is always present while connected, even
            // if announces pause; expired unpaired devices disappear.
            if (!online && !paired && !connected) continue;
            if (paired || connected) pairedListed = true;
            JSONObject o = new JSONObject();
            try {
                o.put("id", d.id); o.put("name", d.name); o.put("type", d.type);
                // Display the address we actually hear it from (source IP);
                // while connected, the working IP.
                String displayIp = connected && pcIp != null ? pcIp : d.ip;
                o.put("ip", displayIp != null ? displayIp : "");
                o.put("sourceIp", d.sourceIp != null ? d.sourceIp : JSONObject.NULL);
                o.put("ips", new JSONArray(d.candidates()));
                o.put("via", displayIp != null && !displayIp.isEmpty()
                        ? IpCandidates.viaLabel(displayIp) : JSONObject.NULL);
                o.put("battery", d.battery != null ? d.battery : JSONObject.NULL);
                o.put("latency", online || connected ? d.latency : -1);
                o.put("online", online || connected);
                o.put("paired", paired);
                o.put("connected", connected);
                o.put("lastSeen", d.lastSeen);
            } catch (Exception ignored) {}
            arr.put(o);
        }
        // Paired/connected PC never seen this session: greyed last-seen
        // entry (still tappable — Connect walks the stored candidates).
        if (!pairedListed && prefs.pairedToken() != null && prefs.pairedId() != null) {
            JSONObject o = new JSONObject();
            try {
                o.put("id", prefs.pairedId());
                o.put("name", prefs.pairedName() != null ? prefs.pairedName() : "Paired PC");
                o.put("type", "pc");
                String displayIp = isConnected() && pcIp != null ? pcIp
                        : (prefs.pairedIp() != null ? prefs.pairedIp() : "");
                o.put("ip", displayIp);
                o.put("sourceIp", JSONObject.NULL);
                o.put("ips", new JSONArray(prefs.pairedIps()));
                o.put("via", displayIp.isEmpty() ? JSONObject.NULL
                        : IpCandidates.viaLabel(displayIp));
                o.put("battery", JSONObject.NULL);
                o.put("latency", -1);
                o.put("online", isConnected());
                o.put("paired", true);
                o.put("connected", isConnected());
                o.put("lastSeen", prefs.pairedLastSeen());
            } catch (Exception ignored) {}
            arr.put(o);
        }
        return arr.toString();
    }

    public String statusText() {
        if (isConnected()) {
            long now = System.currentTimeMillis();
            boolean micLive = prefs.micOn() && micActive
                    && micLastSentAt > 0 && now - micLastSentAt < 3000;
            boolean speakerLive = prefs.speakerOn() && speakerLastRxAt > 0
                    && now - speakerLastRxAt < 3000;
            StringBuilder sb = new StringBuilder("Linked to ")
                    .append(pcName != null ? pcName : "PC");
            if (pcIp != null) sb.append(" via ").append(IpCandidates.viaLabel(pcIp));
            if (latencyMs >= 0) sb.append(" · ").append(latencyMs).append(" ms");
            sb.append(" · mic ").append(!prefs.micOn() ? "off"
                    : prefs.muted() ? "muted" : micLive ? "live" : "waiting");
            sb.append(" · speaker ").append(!prefs.speakerOn() ? "off"
                    : prefs.speakerMuted() ? "muted"
                    : speakerLive ? "live" : "waiting for PC sound");
            return sb.toString();
        }
        if ("connecting".equals(status)) return "Connecting…";
        if (prefs.pairedToken() != null) {
            return "Searching for " + (prefs.pairedName() != null ? prefs.pairedName() : "your PC")
                    + " on Wi-Fi or Tailscale…";
        }
        return "Not paired yet — open Lynvia to pair with your PC";
    }

    // ============================================================ helpers
    private Device deviceByIp(String ip) {
        if (ip == null) return null;
        for (Device d : devices.values()) {
            if (ip.equals(d.sourceIp) || ip.equals(d.ip) || d.ips.contains(ip)) {
                return d;
            }
        }
        return null;
    }

    private long lastStatePush = 0, lastDevicesPush = 0;
    private void pushState() {
        lastStatePush = System.currentTimeMillis();
        String j = stateJson();
        for (Listener l : listeners) l.onState(j);
    }
    private void pushStateThrottled() {
        if (System.currentTimeMillis() - lastStatePush > 1000) pushState();
    }
    private void pushDevices() {
        lastDevicesPush = System.currentTimeMillis();
        String j = devicesJson();
        for (Listener l : listeners) l.onDevices(j);
    }
    private void pushDevicesThrottled() {
        if (System.currentTimeMillis() - lastDevicesPush > 700) pushDevices();
    }
    private void event(String msg, boolean isError) {
        for (Listener l : listeners) l.onEvent(msg, isError);
    }

    /** All own IPv4 addresses, ordered LAN > Tailscale > other. */
    public List<String> localIps() {
        List<String> found = new ArrayList<>();
        try {
            Enumeration<NetworkInterface> ifs = NetworkInterface.getNetworkInterfaces();
            while (ifs.hasMoreElements()) {
                NetworkInterface ni = ifs.nextElement();
                if (!ni.isUp() || ni.isLoopback()) continue;
                Enumeration<InetAddress> addrs = ni.getInetAddresses();
                while (addrs.hasMoreElements()) {
                    InetAddress a = addrs.nextElement();
                    if (a instanceof java.net.Inet4Address) {
                        String h = a.getHostAddress();
                        if (h != null && !h.startsWith("127.")
                                && !h.startsWith("169.254.")
                                && !"0.0.0.0".equals(h)) {
                            found.add(h);
                        }
                    }
                }
            }
        } catch (Exception ignored) {}
        return IpCandidates.order(found);
    }

    public String localIp() {
        List<String> ips = localIps();
        return ips.isEmpty() ? null : ips.get(0);
    }

    public Integer batteryPct() {
        try {
            Intent i = ctx.registerReceiver(null,
                    new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
            if (i == null) return null;
            int level = i.getIntExtra(BatteryManager.EXTRA_LEVEL, -1);
            int scale = i.getIntExtra(BatteryManager.EXTRA_SCALE, -1);
            if (level < 0 || scale <= 0) return null;
            return Math.round(level * 100f / scale);
        } catch (Exception e) {
            return null;
        }
    }

    public boolean isBatteryExempt() {
        try {
            PowerManager pm = (PowerManager) ctx.getSystemService(Context.POWER_SERVICE);
            return pm != null && pm.isIgnoringBatteryOptimizations(ctx.getPackageName());
        } catch (Exception e) {
            return false;
        }
    }

    static JSONObject obj(Object... kv) {
        JSONObject o = new JSONObject();
        try {
            for (int i = 0; i + 1 < kv.length; i += 2) o.put(String.valueOf(kv[i]), kv[i + 1]);
        } catch (Exception ignored) {}
        return o;
    }
    static double clamp(double v, double lo, double hi) {
        return v < lo ? lo : (v > hi ? hi : v);
    }
    static void sleep(long ms) {
        try { Thread.sleep(ms); } catch (InterruptedException ignored) {}
    }
}
