#!/usr/bin/env python3
"""Static UI checks for Lynvia Android v1.0.3.

Verifies the toast can never truncate, error toasts stay ~6s, the
diagnostic card + Tailscale chip + live audio diagnostic exist,
version labels are 1.0.3, v1.0.3 motion CSS is present (spring toggle
snap, tab/card entrance, pulse, toast/sheet slide, reduced-motion),
chips are fully rounded pills, no build/office stray text, and the
device-list dedupe merges duplicates (run for real under node when
available).
Run: python3 tests/ui_static_test.py   (exit 1 on failure)
"""
import json
import pathlib
import re
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
html = (ROOT / "app/src/main/assets/ui/index.html").read_text(encoding="utf-8")
manifest = (ROOT / "app/src/main/AndroidManifest.xml").read_text(encoding="utf-8")
java = {name: (ROOT / f"app/src/main/java/com/lynvia/app/{name}.java")
        .read_text(encoding="utf-8")
        for name in ("Engine", "Prefs", "MainActivity", "QrScanActivity")}

checks = 0


def ok(cond, what):
    global checks
    checks += 1
    if not cond:
        print("FAIL", what)
        sys.exit(1)
    print("ok  ", what)


toast_css = re.search(r"\.toast\{([^}]*)\}", html).group(1)
ok("nowrap" not in toast_css, "toast CSS has no nowrap")
ok("ellipsis" not in toast_css, "toast CSS has no ellipsis truncation")
ok("white-space:normal" in toast_css, "toast wraps text")
ok("isError?6000:2500" in html, "error toast 6s / normal 2.5s")
ok('classList.toggle("error"' in html, "error toast styling toggled")
ok('id="diagCard"' in html and 'id="diagTestBtn"' in html
   and 'id="diagRows"' in html, "diagnostic card present in Settings")
ok("renderDiag" in html and "DIAG_RESULT" in html,
   "diagnostic rendering wired")
ok('cmd:"testConnection"' in html, "Test connection button wired")
ok('d.via==="Tailscale"' in html and 'via.textContent="Tailscale"' in html,
   "nearby Tailscale chip")
ok("ips:pairTarget.ips" in html, "pair sheet sends candidate list")
ok("Version 1.0.3" in html and 'version:"1.0.3"' in html,
   "UI version label 1.0.3")
ok('android:versionCode="4"' in manifest
   and 'android:versionName="1.0.3"' in manifest,
   "manifest versionCode 4 / 1.0.3")
ok(all(v not in html for v in ("1.0.0", "1.0.1", "1.0.2")),
   "no stale version label in UI")
ok('id="micDiag"' in html and 'id="speakerDiag"' in html
   and "renderAudioDiag" in html,
   "live mic/speaker audio diagnostic present")
ok('data-setting-switch="forcePhoneAudio"' in html,
   "phone speaker & mic (ignore Bluetooth) toggle present")
ok("No PC sound received yet" in html,
   "speaker title is honest before packets arrive")
ok("PC IS sending sound, but the speaker channel is OFF" in html,
   "speaker-off-while-PC-sends warning present")

# ---- v1.0.3 motion ----
ok("--ease-spring:cubic-bezier(.34,1.45,.64,1)" in html
   and "--ease-snap:cubic-bezier(.34,1.56,.64,1)" in html,
   "spring easing tokens present")
ok("@keyframes cardIn" in html and ".pscreen.active>*" in html
   and "animation-delay:.04s" in html,
   "tab transition + card entrance stagger")
ok('"--panel-x"' in html and "screenOrder" in html,
   "directional tab slide wired in goto()")
# toggle snap: overshoot knob travel, synced track, press stretch + settle
switch_css = re.search(r"\.switch\{([^}]*)\}", html).group(1)
knob_css = re.search(r"\.switch::after\{([^}]*)\}", html).group(1)
ok("border-radius:999px" in switch_css
   and "transition:background .26s" in switch_css,
   "toggle track pill + synced colour transition")
ok("transition:transform .27s var(--ease-snap)" in knob_css,
   "toggle knob springy overshoot travel ~270ms")
ok(".switch:active::after{width:27px}" in html
   and '.switch[aria-checked="true"]:active::after{transform:translateX(13px)}'
       in html,
   "toggle knob stretches on press (both states)")
ok(".btn:active{transform:scale(.965)}" in html
   and ".icon-btn:active" in html and "scale(.92)" in html
   and ".bottom-nav button:active{transform:scale(.93)}" in html,
   "button / icon / nav press feedback")
ok("@keyframes dotPulse" in html and ".pulse.on::after" in html
   and ".phone-head p .dot.on::after" in html,
   "connected-status pulse ring (transform/opacity)")
ok("transform:scaleY(.14)" in html and 'bars[j].style.transform="scaleY("'
   in html and "transition:height" not in html,
   "waveform on transform scaleY, no height animation")
ok(".toast.show{opacity:1;transform:translate(-50%,0) scale(1)}" in html
   and "translate(-50%,16px) scale(.96)" in html,
   "toast slide+fade in/out")
ok(".sheet-wrap.show .sheet{transform:none}" in html
   and "translateY(105%)" in html and "visibility:hidden" in html,
   "pair sheet slide + backdrop fade")
ok("@media (prefers-reduced-motion:reduce)" in html,
   "prefers-reduced-motion respected")
ok("transition:all" not in html, "no transition:all (transform/opacity only)")

# ---- chips/badges fully rounded pills, no square corners ----
pill_css = re.search(r"\.pill\{([^}]*)\}", html).group(1)
ok("border-radius:999px" in pill_css and "white-space:nowrap" in pill_css,
   "chips/badges fully rounded pill")
for cls in ("pill ok", "pill off", "pill paired", "pill warn", "pill bad",
            "pill via"):
    ok(f".{cls.replace(' ', '.')}" + "{" in html, f"soft tint for .{cls}")
radii = [int(r) for r in re.findall(r"border-radius:(\d+)px", html)]
ok(radii and min(radii) >= 8,
   f"no hard-square corners (min border-radius {min(radii)}px)")

# ---- stray build/office/marketing text ----
for stray in ("Windows x64", "x86", "32-bit", "office PC", "Also ships",
              "older office"):
    ok(stray not in html, f"no stray text {stray!r} in Android UI")

# ---- device dedupe: present + functional under node ----
ok("function dedupeDevices" in html and "function sameDevice" in html
   and "dedupeDevices(devices)" in html
   and "id:d.connectId||d.id" in html,
   "device dedupe wired, Connect keeps paired id")
node = shutil.which("node")
if node:
    start = html.index("function deviceIps")
    end = html.index("function renderDevices")
    harness = html[start:end] + """
var cases = {
  connectedPlusStalePaired: dedupeDevices([
    {id:"pc-new",name:"DESKTOP-PC",type:"pc",ip:"192.168.1.10",
     ips:["192.168.1.10"],online:true,paired:false,connected:true,
     latency:3,lastSeen:200},
    {id:"pc-old",name:"DESKTOP-PC",type:"pc",ip:"192.168.1.10",
     ips:["192.168.1.10","100.64.0.5"],online:false,paired:true,
     connected:false,latency:-1,lastSeen:100}]),
  sameIdTwice: dedupeDevices([
    {id:"pc1",name:"PC",type:"pc",ip:"192.168.1.10",online:true,
     paired:true,connected:false,latency:5,lastSeen:1},
    {id:"pc1",name:"PC",type:"pc",ip:"192.168.1.10",online:true,
     paired:true,connected:true,latency:4,lastSeen:2}]),
  ipChangedPairedVsConnected: dedupeDevices([
    {id:"pc-new",name:"My PC",type:"pc",ip:"192.168.1.99",online:true,
     paired:false,connected:true,latency:2,lastSeen:9},
    {id:"pc-old",name:"My PC",type:"pc",ip:"192.168.1.10",online:false,
     paired:true,connected:false,latency:-1,lastSeen:1}]),
  distinctPcsKept: dedupeDevices([
    {id:"a",name:"Office-PC",type:"pc",ip:"192.168.1.10",online:true,
     paired:true,connected:true,latency:2,lastSeen:9},
    {id:"b",name:"Laptop",type:"pc",ip:"192.168.1.11",online:true,
     paired:false,connected:false,latency:6,lastSeen:9}]),
  sameNameDifferentIpBothUnpairedKept: dedupeDevices([
    {id:"a",name:"DESKTOP",type:"pc",ip:"192.168.1.10",online:true,
     paired:false,connected:false,latency:2,lastSeen:9},
    {id:"b",name:"DESKTOP",type:"pc",ip:"192.168.1.11",online:true,
     paired:false,connected:false,latency:6,lastSeen:9}])
};
console.log(JSON.stringify(cases));
"""
    out = subprocess.run([node, "-e", harness], capture_output=True,
                         text=True, timeout=30)
    ok(out.returncode == 0, f"dedupe harness runs ({out.stderr.strip()[:200]})")
    r = json.loads(out.stdout)
    m = r["connectedPlusStalePaired"]
    ok(len(m) == 1 and m[0]["connected"] and m[0]["paired"]
       and m[0]["connectId"] == "pc-old" and m[0]["latency"] == 3
       and "100.64.0.5" in m[0]["ips"],
       "connected + stale paired merge to one row, connected wins")
    m = r["sameIdTwice"]
    ok(len(m) == 1 and m[0]["connected"], "same id twice -> one row")
    m = r["ipChangedPairedVsConnected"]
    ok(len(m) == 1 and m[0]["connected"] and m[0]["paired"]
       and m[0]["connectId"] == "pc-old",
       "paired vs connected same name (IP changed) -> one row")
    ok(len(r["distinctPcsKept"]) == 2, "distinct PCs both kept")
    ok(len(r["sameNameDifferentIpBothUnpairedKept"]) == 2,
       "same-name unpaired PCs at different IPs both kept")
else:
    print("skip dedupe functional run (no node)")

# ---- Inter everywhere ----
ok("@font-face{font-family:Inter;src:url(inter.ttf)" in html,
   "bundled Inter @font-face")
ok("font-family:Inter,sans-serif" in html
   and "system-ui" not in html and "Segoe UI" not in html,
   "body font Inter, no system fallback leaking")
ok("input,select,textarea,output{font-family:Inter,sans-serif}" in html
   and "::placeholder{font-family:Inter,sans-serif}" in html
   and "button{font:inherit" in html,
   "inputs/buttons/toast/placeholders all Inter")
ok('Typeface.createFromAsset(getAssets(), "ui/inter.ttf")'
   in java["QrScanActivity"], "QR scanner hint uses bundled Inter")
ok("monospace" not in html and "font-family:" in html
   and html.count("font-family:") == 4,
   "no other font-family anywhere in UI")

# ---- speaker/mic icon mute (v1.0.3) ----
ok('id="speakerBtn"' in html and 'aria-label="Mute phone speaker"' in html
   and "ic-muted" in html and "Speaker muted" in html,
   "speaker icon is a mute button with muted-slash icon + label")
ok('setSetting("speakerMuted",state.speakerMuted)' in html
   and "speakerMuted:false" in html,
   "speaker mute state wired from icon")
ok("Muted — PC sound is arriving, but the phone speaker is silent" in html
   and '"speaker muted"' in html,
   "diagnostics/summary honestly show muted, never fake playing")
ok("if(state.speakerMuted&&v>0)" in html
   and 'setSetting("speakerMuted",false)' in html,
   "raising volume slider unmutes")
ok('id="micBtn"' in html and 'micBtn.classList.toggle("is-muted"' in html
   and "@keyframes iconPop" in html and ".icon-swap .ic-muted" in html,
   "mic icon same mute pattern + spring icon swap/pop")
ok('getBoolean("speaker_muted", false)' in java["Prefs"],
   "Prefs speaker_muted persisted")
ok('case "speakerMuted": p.putBool("speaker_muted"' in java["MainActivity"],
   "bridge accepts speakerMuted setting")
ok('o.put("speaker_muted", prefs.speakerMuted())' in java["Engine"]
   and 'o.has("speaker_muted")' in java["Engine"]
   and 'o.put("speakerMuted", prefs.speakerMuted())' in java["Engine"],
   "speaker_muted synced both ways with PC + to UI")
ok("float vol = prefs.speakerMuted() ? 0f : prefs.volume();"
   in java["Engine"],
   "mute = zero playback gain only (stream/connection/volume kept)")
ok('prefs.speakerMuted() ? "muted"' in java["Engine"],
   "status/notification text shows speaker muted")

print(f"\nALL {checks} UI CHECKS PASSED")
