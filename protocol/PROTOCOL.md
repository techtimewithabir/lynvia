# Lynvia Protocol v1.1 (shared spec — Android + Windows host MUST match)

## Ports
- UDP 47810: discovery announcements (broadcast 255.255.255.255 + subnet
  broadcast, egressing the real LAN interface; plus unicast to paired peers)
- TCP 47811: control channel (phone connects to PC host; host listens)
- UDP 47812: audio phone->PC (microphone)
- UDP 47813: audio PC->phone (speaker)
- UDP 47814: input events phone->PC (touchpad/keyboard/media), also ping/pong

## Discovery (realtime nearby devices)
Every 1s each side broadcasts one UTF-8 JSON datagram to UDP 47810:
{"app":"lynvia","v":1,"id":"<stable uuid>","name":"Android Phone","type":"phone"|"pc",
 "ip":"192.168.1.5","ips":["192.168.1.5","100.64.1.20"],"tcp":47811,
 "battery":82|null,"paired":true|false,"ts":<epoch ms>}
- Receivers keep a table keyed by id; entry expires 4s after last announcement
  (device leaving WiFi disappears from list within ~4s; arriving appears within ~1s).
- UI list updates live from this table (name, type, IP, battery, last-seen when expired
  keep greyed "last seen HH:MM" for paired devices only, online dot otherwise removed).
- Ping: UDP 47814 {"t":"ping","ts":...} -> replies {"t":"pong","ts":...} to the
  sender; RTT shown as latency ms. Measure every 2s for listed devices,
  pinging every candidate IP; the pong proves the reachable path and updates
  latency + best IP / via label (LAN or Tailscale).

## Pairing
- First pair: PC shows 6-digit code + QR
  (lynvia://pair?ip=<first>&ips=<comma-separated ordered list>&port=47811&code=123456&id=..).
- Phone sends TCP line: {"t":"pair","code":"123456","id":"..","name":"..","ips":[...]} ->
  host replies {"t":"paired","token":"<random>","name":"<PC name>","id":"<host id>",
  "ips":[ordered host candidates]} or {"t":"pair_fail"}.
- Both sides store id+token+name (+ peer candidate IPs). Reconnect:
  {"t":"hello","id":"..","token":"..","name":"..","ips":[...]}
  -> {"t":"welcome","name":"<PC name>","id":"<host id>","ips":[...],"state":{...}}.
  No code needed again (24/7 auto).
- One-tap connect from nearby list: paired device -> hello; unpaired -> prompt code/QR.

## Control channel (TCP 47811, newline-delimited JSON, both directions)
- {"t":"state","mic":bool,"speaker":bool,"touchpad":bool,"muted":bool,
   "gain":0..2,"volume":0..1,"sensitivity":0.2..3,"mode":"low"|"quality",
   "ptt":bool,"battery":int|null}   (either side may send; other applies + echoes UI)
- {"t":"heartbeat","ts":...} every 2s both ways; 6s silence = disconnected -> auto-reconnect
  loop on phone (backoff 1,2,4,8s max), host returns to listening + discovery continues.
- {"t":"bye"} clean disconnect.
- {"t":"level","mic":0..1,"speaker":0..1} optional 10Hz real level for meters.

## Audio (UDP, binary)
Header 12 bytes: magic "LY" (2) | stream u8 (1=mic,2=speaker) | seq u32 BE |
timestamp_ms u32 BE | payload_len u16 BE... total 2+1+1pad+4+4 = 12 with 1 pad byte.
Payload: PCM s16le. Mic: 48000 Hz mono, 10ms frames (480 samples=960B).
Speaker: 48000 Hz stereo, 10ms frames (1920B). Quality mode: 20ms frames, larger jitter buffer.
Receiver: jitter buffer (low: 30ms target, quality: 120ms), drop late seq, conceal gaps
with silence, real RMS level computed from payload for meters. Gain applied at source (mic)
and at phone playback (volume). Mute/PTT stops sending (or sends silence frames at 10Hz
so meters honestly read zero and stream stays alive).

## Input (UDP 47814, JSON datagrams, phone->PC)
- {"t":"move","dx":float,"dy":float}  (already scaled by sensitivity on phone)
- {"t":"click","button":"left"|"right"|"middle","action":"down"|"up"|"click"}
- {"t":"scroll","dy":float,"dx":float}
- {"t":"key","text":"..."} typed text (unicode) ; {"t":"keycode","code":"ENTER|ESC|TAB|
  BACKSPACE|DELETE|LEFT|RIGHT|UP|DOWN|HOME|END|PAGE_UP|PAGE_DOWN|F1..F12","mod":["ctrl","alt","shift","win"]}
- {"t":"media","action":"play_pause|next|prev|vol_up|vol_down|mute"}
Host applies via SendInput. Input only accepted from the paired/connected phone IP+session.

## Identity
- PC name = Windows computer name (editable in Settings). Phone name = device model
  (editable). Stable UUID generated once, persisted.

## v1.1 multi-address rules (LAN + Tailscale + virtual adapters)

Real-device failure this fixes: a PC with Tailscale and VirtualBox announced
only one arbitrary address (its Tailscale 100.64.1.20, later its VirtualBox
Host-Only 192.168.56.1) and pairing dead-ended with "Could not reach ...".

- IP classification: LAN = RFC1918 (192.168/16, 10/8, 172.16/12);
  Tailscale = 100.64/10; other = the rest. Candidate lists are ordered
  LAN first, then Tailscale, then other, stable within a class.
- Virtual adapters (VirtualBox Host-Only, VMware, Hyper-V vEthernet, WSL,
  Docker; heuristically 192.168.56.x, and APIPA 169.254/16 last) are
  deprioritized below Tailscale: a phone can reach a tailnet address but
  never a host-only/NAT-switch address. They stay in the list as a last
  resort and are never primary while a real Wi-Fi/Ethernet LAN exists.
  The Windows host enumerates adapters with names + default gateways
  (ipconfig) for this: a LAN adapter WITH a default gateway is the primary
  candidate; a LAN address known to have no gateway (host-only/second NIC)
  ranks below Tailscale. OpenVPN TAP/Wintun/WireGuard adapters are
  deprioritized like other virtual adapters; disconnected adapters (no
  IPv4) are omitted.
- "ip" is always the first candidate (back-compat); "ips" is the full
  ordered list. This applies to discovery announces (both sides), the QR
  pair URI, and the host paired/welcome replies (which also carry host "id").
- Discovery broadcast egresses the real LAN interface (socket bound to that
  IP) so the packet SOURCE address a phone sees is the LAN address, never a
  virtual/Tailscale one. Receivers may treat the source IP as a primary
  candidate and must accept announces from any source IP.
- After pairing, both sides also send the discovery announce UNICAST to the
  paired peer's known candidate IPs every 1s — broadcast does not cross
  Tailscale, so realtime nearby + heartbeat keep working over Tailscale.
  Device entries store the candidate "ips" list plus a "via" label
  ("LAN" / "Tailscale" / "") derived from the best/current IP (latest
  announce source, pong-proven path, or live session IP). UI shows the LAN
  address preferentially with an honest via label.
- All host sockets bind "" (all interfaces). The session IP is the actual
  TCP source IP: mic (47812) and input (47814) are accepted from exactly
  that IP, speaker packets (47813) go back to it, ping replies go to the
  sender — so manual-IP/Tailscale pairing works end to end on whichever
  path the phone connected. Windows firewall rules use profile=any (the
  Tailscale adapter / a Public-profile LAN is not private/domain).
