package com.lynvia.app;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Build;

import java.util.ArrayList;
import java.util.List;
import java.util.UUID;

/** Persistent identity, settings and pairing. All values survive restarts. */
public final class Prefs {
    private final SharedPreferences sp;

    public Prefs(Context ctx) {
        sp = ctx.getSharedPreferences("lynvia", Context.MODE_PRIVATE);
        if (!sp.contains("id")) {
            sp.edit().putString("id", UUID.randomUUID().toString()).apply();
        }
    }

    public String id() { return sp.getString("id", ""); }

    public String deviceName() {
        String n = sp.getString("device_name", null);
        if (n == null || n.trim().isEmpty()) {
            n = Build.MODEL != null ? Build.MODEL : "Android phone";
        }
        return n;
    }
    public void setDeviceName(String n) { sp.edit().putString("device_name", n).apply(); }

    // ---- settings ----
    public boolean micOn()        { return sp.getBoolean("mic_on", true); }
    public boolean speakerOn()    { return sp.getBoolean("speaker_on", true); }
    public boolean touchpadOn()   { return sp.getBoolean("touchpad_on", true); }
    public boolean muted()        { return sp.getBoolean("muted", false); }
    /** Speaker icon mute (v1.0.3): silences playback gain only — the
     *  channel/stream stay up and the volume setting is kept, so
     *  unmuting restores the previous volume. Wire name: speaker_muted. */
    public boolean speakerMuted() { return sp.getBoolean("speaker_muted", false); }
    public boolean pttMode()      { return sp.getBoolean("ptt_mode", false); }
    public boolean noise()        { return sp.getBoolean("noise", true); }
    public boolean echo()         { return sp.getBoolean("echo", true); }
    public boolean agc()          { return sp.getBoolean("agc", true); }
    public boolean autoConnect()  { return sp.getBoolean("auto_connect", true); }
    public boolean screenOffPlay(){ return sp.getBoolean("screen_off_play", true); }
    /** Pin mic+speaker to the phone's own mic/loudspeaker, ignoring a
     *  connected Bluetooth headset. Default ON (v1.0.2). */
    public boolean forcePhoneAudio(){ return sp.getBoolean("force_phone_audio", true); }
    /** gain in dB, -12..+24 (preview slider); wire value clamped to protocol 0..2 */
    public float gainDb()         { return sp.getFloat("gain_db", 6f); }
    public float volume()         { return sp.getFloat("volume", 0.72f); }
    public float sensitivity()    { return sp.getFloat("sensitivity", 1.4f); }
    public String mode()          { return sp.getString("mode", "low"); }

    public void putBool(String k, boolean v)  { sp.edit().putBoolean(k, v).apply(); }
    public void putFloat(String k, float v)   { sp.edit().putFloat(k, v).apply(); }
    public void putString(String k, String v) { sp.edit().putString(k, v).apply(); }

    // ---- pairing (single paired PC; re-pairing replaces it) ----
    public String pairedId()    { return sp.getString("paired_id", null); }
    public String pairedToken() { return sp.getString("paired_token", null); }
    public String pairedName()  { return sp.getString("paired_name", null); }
    /** Last IP that actually worked (set on successful connect). */
    public String pairedIp()    { return sp.getString("paired_ip", null); }
    public long pairedLastSeen(){ return sp.getLong("paired_last_seen", 0); }

    /**
     * Full ordered candidate list for the paired PC (protocol v1.1),
     * LAN first, then Tailscale, then other. Falls back to the single
     * last-working IP for pairings stored by v1.0.0.
     */
    public List<String> pairedIps() {
        List<String> ips = IpCandidates.parseCsv(sp.getString("paired_ips", null));
        String last = pairedIp();
        if (last != null && IpCandidates.isIpv4(last) && !ips.contains(last)) {
            ips.add(last);
        }
        return IpCandidates.order(ips);
    }

    public void savePairing(String id, String token, String name, String ip) {
        savePairing(id, token, name, ip, null);
    }

    public void savePairing(String id, String token, String name, String ip,
                            List<String> ips) {
        List<String> all = new ArrayList<>();
        if (ips != null) all.addAll(ips);
        if (ip != null) all.add(ip);
        sp.edit().putString("paired_id", id)
                 .putString("paired_token", token)
                 .putString("paired_name", name)
                 .putString("paired_ip", ip)
                 .putString("paired_ips", IpCandidates.toCsv(IpCandidates.order(all)))
                 .putLong("paired_last_seen", System.currentTimeMillis())
                 .apply();
    }

    /**
     * Seen again (discovery announce): refresh name, last-seen and the
     * candidate list. Deliberately does NOT overwrite paired_ip — that is
     * the last address that actually connected, and an announce may carry
     * a virtual-adapter address that does not work.
     */
    public void touchPaired(String name, List<String> ips) {
        SharedPreferences.Editor e = sp.edit()
                .putLong("paired_last_seen", System.currentTimeMillis());
        if (name != null && !name.isEmpty()) e.putString("paired_name", name);
        if (ips != null && !ips.isEmpty()) {
            List<String> all = new ArrayList<>(ips);
            all.addAll(pairedIps());
            e.putString("paired_ips", IpCandidates.toCsv(IpCandidates.order(all)));
        }
        e.apply();
    }

    /** Refresh stored candidates from a welcome/paired reply's "ips". */
    public void refreshPairedIps(List<String> ips, String workingIp) {
        if ((ips == null || ips.isEmpty()) && workingIp == null) return;
        List<String> all = new ArrayList<>();
        if (ips != null) all.addAll(ips);
        all.addAll(pairedIps());
        if (workingIp != null) all.add(workingIp);
        SharedPreferences.Editor e = sp.edit()
                .putString("paired_ips", IpCandidates.toCsv(IpCandidates.order(all)));
        if (workingIp != null) e.putString("paired_ip", workingIp);
        e.apply();
    }

    public void clearPairing() {
        sp.edit().remove("paired_id").remove("paired_token")
                 .remove("paired_name").remove("paired_ip")
                 .remove("paired_ips")
                 .remove("paired_last_seen").apply();
    }
    public boolean isPaired(String id) {
        return id != null && id.equals(pairedId()) && pairedToken() != null;
    }
}
