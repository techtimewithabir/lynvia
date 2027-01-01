package com.lynvia.app;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.PowerManager;
import android.provider.Settings;
import android.view.View;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Toast;

import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

/**
 * WebView UI (assets/ui/index.html) replicating the approved preview phone
 * screens, wired to the native Engine through a JSON command bridge.
 * JS -> Native.cmd(json) ; Native -> window.onNativeState/Devices/Level/Event
 */
public class MainActivity extends Activity implements Engine.Listener {

    private WebView web;
    private Engine engine;
    private boolean pageReady = false;
    private static final int REQ_PERMS = 41;
    private static final int REQ_QR = 42;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        engine = Engine.get(this);

        web = new WebView(this);
        WebSettings ws = web.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true);
        ws.setMediaPlaybackRequiresUserGesture(false);
        ws.setSupportZoom(false);
        web.setWebChromeClient(new WebChromeClient());
        web.setWebViewClient(new WebViewClient() {
            @Override public void onPageFinished(WebView v, String url) {
                pageReady = true;
                pushAll();
            }
        });
        web.addJavascriptInterface(new Bridge(), "Native");
        web.setBackgroundColor(0xfff7f8fa);
        setContentView(web);
        web.loadUrl("file:///android_asset/ui/index.html");

        engine.addListener(this);
        requestNeededPermissions();
        startServiceIfAllowed();
    }

    @Override
    protected void onResume() {
        super.onResume();
        engine.setUiVisible(true);
        startServiceIfAllowed();
        if (pageReady) pushAll();
    }

    @Override
    protected void onPause() {
        engine.setUiVisible(false);
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        engine.removeListener(this);
        if (web != null) web.destroy();
        super.onDestroy();
    }

    @Override
    public void onBackPressed() {
        // Let the UI close sheets/screens first
        web.evaluateJavascript(
                "window.onNativeBack ? window.onNativeBack() : false",
                value -> { if (!"true".equals(value)) finish(); });
    }

    private void startServiceIfAllowed() {
        // Microphone foreground service needs RECORD_AUDIO on Android 14+.
        // Without it, run the engine in-process so discovery/pairing still
        // work honestly; the UI shows the permission state.
        boolean mic = checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                == PackageManager.PERMISSION_GRANTED;
        if (mic) {
            try {
                Intent svc = new Intent(this, LynviaService.class);
                if (Build.VERSION.SDK_INT >= 26) startForegroundService(svc);
                else startService(svc);
                return;
            } catch (Exception ignored) {}
        }
        engine.start();
    }

    private void requestNeededPermissions() {
        List<String> need = new ArrayList<>();
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                != PackageManager.PERMISSION_GRANTED) {
            need.add(Manifest.permission.RECORD_AUDIO);
        }
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            need.add(Manifest.permission.POST_NOTIFICATIONS);
        }
        if (!need.isEmpty()) {
            requestPermissions(need.toArray(new String[0]), REQ_PERMS);
        }
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] results) {
        super.onRequestPermissionsResult(code, perms, results);
        startServiceIfAllowed();
        if (pageReady) pushAll();
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQ_QR && resultCode == RESULT_OK && data != null) {
            String text = data.getStringExtra("qr");
            if (text != null) handlePairUri(text);
        }
    }

    /**
     * lynvia://pair?ip=<first>&ips=<comma list>&port=47811&code=..&id=..
     * (protocol v1.1; "ips" absent in v1.0.0 QRs — fall back to "ip").
     * Candidates are tried in list order until one answers.
     */
    private void handlePairUri(String text) {
        try {
            Uri u = Uri.parse(text.trim());
            if (!"lynvia".equals(u.getScheme())) {
                toastLong("That QR code is not a Lynvia pairing code");
                return;
            }
            String ip = u.getQueryParameter("ip");
            String code = u.getQueryParameter("code");
            String id = u.getQueryParameter("id");
            String portS = u.getQueryParameter("port");
            int port = portS != null ? Integer.parseInt(portS) : 47811;
            List<String> ips = IpCandidates.parseCsv(u.getQueryParameter("ips"));
            if (ips.isEmpty() && ip != null && IpCandidates.isIpv4(ip.trim())) {
                ips.add(ip.trim());
            }
            if (ips.isEmpty() || code == null) {
                toastLong("Pairing QR is missing its address or code");
                return;
            }
            engine.pairCandidates(ips, port, code, id);
            toast("Pairing with " + ips.get(0)
                    + (ips.size() > 1 ? " (+" + (ips.size() - 1) + " fallback)"
                                      : "") + "…");
        } catch (Exception e) {
            toastLong("Could not read that pairing code");
        }
    }

    private void toast(String msg) {
        runOnUiThread(() -> Toast.makeText(this, msg, Toast.LENGTH_SHORT).show());
    }

    private void toastLong(String msg) {
        runOnUiThread(() -> Toast.makeText(this, msg, Toast.LENGTH_LONG).show());
    }

    // ------------------------------------------------------------ JS bridge
    public final class Bridge {
        /** Returns a JSON string for queries, "" for actions. */
        @JavascriptInterface
        public String cmd(String json) {
            try {
                JSONObject o = new JSONObject(json);
                String c = o.optString("cmd");
                Prefs p = engine.prefs;
                switch (c) {
                    case "getState": return engine.stateJson();
                    case "getDevices": return engine.devicesJson();
                    case "set": {
                        String key = o.optString("key");
                        switch (key) {
                            case "micOn": p.putBool("mic_on", o.optBoolean("value")); break;
                            case "speakerOn": p.putBool("speaker_on", o.optBoolean("value")); break;
                            case "touchpadOn": p.putBool("touchpad_on", o.optBoolean("value")); break;
                            case "muted": p.putBool("muted", o.optBoolean("value")); break;
                            case "speakerMuted": p.putBool("speaker_muted", o.optBoolean("value")); break;
                            case "pttMode": p.putBool("ptt_mode", o.optBoolean("value")); break;
                            case "autoConnect": p.putBool("auto_connect", o.optBoolean("value")); break;
                            case "screenOffPlay": p.putBool("screen_off_play", o.optBoolean("value")); break;
                            case "forcePhoneAudio": p.putBool("force_phone_audio", o.optBoolean("value"));
                                engine.audioSettingsChanged(); return "";
                            case "gainDb": p.putFloat("gain_db", (float) o.optDouble("value")); break;
                            case "volume": p.putFloat("volume", (float) o.optDouble("value")); break;
                            case "sensitivity": p.putFloat("sensitivity", (float) o.optDouble("value")); break;
                            case "mode": p.putString("mode", o.optString("value", "low")); break;
                            case "deviceName": p.setDeviceName(o.optString("value")); break;
                            case "noise": p.putBool("noise", o.optBoolean("value"));
                                engine.audioSettingsChanged(); return "";
                            case "echo": p.putBool("echo", o.optBoolean("value"));
                                engine.audioSettingsChanged(); return "";
                            case "agc": p.putBool("agc", o.optBoolean("value"));
                                engine.audioSettingsChanged(); return "";
                            default: return "";
                        }
                        engine.settingChanged();
                        return "";
                    }
                    case "connect": engine.connectDevice(o.optString("id")); return "";
                    case "pair": {
                        String pairId = o.has("id") && !o.isNull("id")
                                ? o.optString("id") : null;
                        org.json.JSONArray ipsArr = o.optJSONArray("ips");
                        if (ipsArr != null && ipsArr.length() > 0) {
                            // nearby sheet: source IP first + announced list
                            List<String> ips = new ArrayList<>();
                            for (int i = 0; i < ipsArr.length(); i++) {
                                ips.add(ipsArr.optString(i));
                            }
                            engine.pairCandidates(ips, o.optInt("port", 47811),
                                    o.optString("code"), pairId);
                        } else {
                            // manual IP: entered first, known candidates after
                            engine.pair(o.optString("ip"), o.optInt("port", 47811),
                                    o.optString("code"), pairId);
                        }
                        return "";
                    }
                    case "testConnection": engine.testConnection(); return "";
                    case "disconnect": engine.disconnectUser(); return "";
                    case "unpair": engine.unpair(); return "";
                    case "ptt": engine.setPttHeld(o.optBoolean("held")); return "";
                    case "input": {
                        JSONObject ev = o.optJSONObject("event");
                        if (ev != null) engine.sendInput(ev);
                        return "";
                    }
                    case "scanQr":
                        runOnUiThread(() -> {
                            if (checkSelfPermission(Manifest.permission.CAMERA)
                                    != PackageManager.PERMISSION_GRANTED) {
                                requestPermissions(
                                        new String[]{Manifest.permission.CAMERA}, REQ_PERMS);
                                toast("Allow camera access, then tap Scan again");
                            } else {
                                startActivityForResult(
                                        new Intent(MainActivity.this, QrScanActivity.class),
                                        REQ_QR);
                            }
                        });
                        return "";
                    case "requestPermissions":
                        runOnUiThread(MainActivity.this::requestNeededPermissions);
                        return "";
                    case "batteryExemption":
                        runOnUiThread(() -> {
                            try {
                                PowerManager pm = getSystemService(PowerManager.class);
                                if (pm != null && !pm.isIgnoringBatteryOptimizations(getPackageName())) {
                                    Intent i = new Intent(
                                            Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                                            Uri.parse("package:" + getPackageName()));
                                    startActivity(i);
                                } else {
                                    toast("Battery exemption already granted");
                                }
                            } catch (Exception e) {
                                try {
                                    startActivity(new Intent(
                                            Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS));
                                } catch (Exception ignored) {}
                            }
                        });
                        return "";
                    case "vibrate": {
                        try {
                            android.os.Vibrator v = getSystemService(android.os.Vibrator.class);
                            if (v != null) v.vibrate(android.os.VibrationEffect
                                    .createOneShot(18, android.os.VibrationEffect.DEFAULT_AMPLITUDE));
                        } catch (Exception ignored) {}
                        return "";
                    }
                    default: return "";
                }
            } catch (Exception e) {
                return "";
            }
        }
    }

    // ------------------------------------------------------------ Engine.Listener -> JS
    private void pushAll() {
        onState(engine.stateJson());
        onDevices(engine.devicesJson());
    }

    private void js(String call) {
        if (!pageReady || web == null) return;
        runOnUiThread(() -> {
            if (web != null) web.evaluateJavascript(call, null);
        });
    }

    private static String quote(String s) {
        return "'" + s.replace("\\", "\\\\").replace("'", "\\'")
                .replace("\n", "\\n").replace("\r", "") + "'";
    }

    @Override public void onState(String json) {
        js("window.onNativeState && window.onNativeState(" + quote(json) + ")");
    }
    @Override public void onDevices(String json) {
        js("window.onNativeDevices && window.onNativeDevices(" + quote(json) + ")");
    }
    @Override public void onLevel(double mic, double speaker) {
        js("window.onNativeLevel && window.onNativeLevel(" + mic + "," + speaker + ")");
    }
    @Override public void onEvent(String message, boolean isError) {
        js("window.onNativeEvent && window.onNativeEvent(" + quote(message)
                + "," + isError + ")");
    }
}
