package com.lynvia.app;

import java.util.Arrays;
import java.util.Collections;
import java.util.List;

/**
 * Plain-JVM tests for IpCandidates (protocol v1.1 candidate logic).
 * Run:  javac -encoding UTF-8 -d /tmp/lynvia-test \
 *         app/src/main/java/com/lynvia/app/IpCandidates.java \
 *         tests/IpCandidatesTest.java
 *       java -cp /tmp/lynvia-test com.lynvia.app.IpCandidatesTest
 * Exits non-zero on the first failed check.
 */
public final class IpCandidatesTest {

    private static int checks = 0;

    private static void eq(Object expected, Object actual, String what) {
        checks++;
        if (expected == null ? actual != null : !expected.equals(actual)) {
            System.err.println("FAIL " + what + ": expected <" + expected
                    + "> but got <" + actual + ">");
            System.exit(1);
        }
        System.out.println("ok   " + what + " = " + actual);
    }

    public static void main(String[] args) {
        // ---- classification boundaries ----
        eq(IpCandidates.LAN, IpCandidates.classify("192.168.1.5"), "192.168/16 is LAN");
        eq(IpCandidates.LAN, IpCandidates.classify("10.0.0.7"), "10/8 is LAN");
        eq(IpCandidates.LAN, IpCandidates.classify("172.16.0.1"), "172.16 is LAN");
        eq(IpCandidates.LAN, IpCandidates.classify("172.31.255.254"), "172.31 is LAN");
        eq(IpCandidates.OTHER, IpCandidates.classify("172.32.0.1"), "172.32 is not LAN");
        eq(IpCandidates.OTHER, IpCandidates.classify("172.15.0.1"), "172.15 is not LAN");
        eq(IpCandidates.TAILSCALE, IpCandidates.classify("100.64.0.1"), "100.64 is Tailscale");
        eq(IpCandidates.TAILSCALE, IpCandidates.classify("100.64.1.20"), "Tailscale-range IP");
        eq(IpCandidates.TAILSCALE, IpCandidates.classify("100.127.255.254"), "100.127 is Tailscale");
        eq(IpCandidates.OTHER, IpCandidates.classify("100.128.0.1"), "100.128 is not Tailscale");
        eq(IpCandidates.OTHER, IpCandidates.classify("100.63.0.1"), "100.63 is not Tailscale");
        eq(IpCandidates.OTHER, IpCandidates.classify("8.8.8.8"), "public IP is other");
        eq(IpCandidates.OTHER, IpCandidates.classify("not-an-ip"), "garbage is other");
        eq("Tailscale", IpCandidates.viaLabel("100.64.1.20"), "via label Tailscale");
        eq("LAN", IpCandidates.viaLabel("192.168.56.1"), "via label LAN (VirtualBox)");

        // ---- ordering: LAN, then Tailscale, then other; stable; deduped ----
        eq(Arrays.asList("192.168.1.5", "10.0.0.2", "100.64.1.20", "8.8.8.8"),
           IpCandidates.order(Arrays.asList(
                   "8.8.8.8", "100.64.1.20", "192.168.1.5", "10.0.0.2", "192.168.1.5")),
           "order LAN>Tailscale>other, deduped");
        eq(Collections.emptyList(), IpCandidates.order(null), "order(null) empty");
        eq(Arrays.asList("192.168.1.5"),
           IpCandidates.order(Arrays.asList("", "  ", "bogus", "192.168.1.5", "999.1.1.1")),
           "order drops blanks/garbage");

        // ---- discovery source IP is primary (VirtualBox regression) ----
        // Host announces its VirtualBox host-only 192.168.56.1 (+ Tailscale),
        // but the broadcast packet actually came from the real Wi-Fi address.
        eq(Arrays.asList("192.168.1.5", "192.168.56.1", "100.64.1.20"),
           IpCandidates.sourceFirst("192.168.1.5",
                   Arrays.asList("192.168.56.1", "100.64.1.20")),
           "source IP first, announced are fallbacks");
        eq(Arrays.asList("100.64.1.20", "192.168.1.5"),
           IpCandidates.sourceFirst("100.64.1.20",
                   Arrays.asList("192.168.1.5", "100.64.1.20")),
           "Tailscale source first when announce arrived via Tailscale");
        eq(Arrays.asList("192.168.1.5"),
           IpCandidates.sourceFirst(null, Arrays.asList("192.168.1.5")),
           "no source -> announced ordered");

        // ---- manual entry: entered first, known candidates merged after ----
        eq(Arrays.asList("100.64.1.20", "192.168.1.5"),
           IpCandidates.enteredFirst("100.64.1.20",
                   Arrays.asList("192.168.1.5", "100.64.1.20")),
           "entered IP first, then known LAN fallback");

        // ---- merge + preferred ----
        eq(Arrays.asList("192.168.1.5", "100.64.1.20"),
           IpCandidates.mergeOrdered(Arrays.asList("100.64.1.20"),
                   Arrays.asList("192.168.1.5"), null,
                   Collections.singletonList("100.64.1.20")),
           "mergeOrdered across sources");
        eq("192.168.1.5",
           IpCandidates.preferred(Arrays.asList("100.64.1.20", "192.168.1.5")),
           "preferred picks LAN");
        eq("100.64.1.20",
           IpCandidates.preferred(Collections.singletonList("100.64.1.20")),
           "preferred falls back to first");

        // ---- CSV round-trip (QR ips param / prefs) ----
        eq(Arrays.asList("192.168.1.5", "100.64.1.20"),
           IpCandidates.parseCsv("192.168.1.5, 100.64.1.20,,bogus"),
           "parseCsv");
        eq("192.168.1.5,100.64.1.20",
           IpCandidates.toCsv(Arrays.asList("192.168.1.5", "100.64.1.20")),
           "toCsv");

        // ---- fallback walk: first candidate fails, second is tried ----
        // Simulates the connect loop's candidate walk with a fake dialer:
        // VirtualBox IP times out, Tailscale answers.
        List<String> candidates = IpCandidates.sourceFirst("192.168.56.1",
                Arrays.asList("100.64.1.20"));
        String working = null;
        List<String> tried = new java.util.ArrayList<>();
        List<String> results = new java.util.ArrayList<>();
        for (String ip : candidates) {
            tried.add(ip);
            if ("100.64.1.20".equals(ip)) { working = ip; results.add("reachable"); break; }
            results.add("timeout");
        }
        eq("100.64.1.20", working, "fallback reaches second candidate");
        eq(Arrays.asList("192.168.56.1", "100.64.1.20"), tried,
           "both candidates tried in order");

        // ---- specific failure message lists everything tried ----
        eq("Could not reach PC at 192.168.1.5 (timeout) or 100.64.1.20 (timeout). "
           + "Check Lynvia is running on the PC and both are on the same Wi-Fi or Tailscale.",
           IpCandidates.failureMessage(
                   Arrays.asList("192.168.1.5", "100.64.1.20"),
                   Arrays.asList("timeout", "timeout")),
           "failure message (timeout x2)");
        eq("Could not reach PC at 192.168.56.1 (connection refused — Lynvia Host "
           + "not running there). Check Lynvia is running on the PC and both are "
           + "on the same Wi-Fi or Tailscale.",
           IpCandidates.failureMessage(
                   Collections.singletonList("192.168.56.1"),
                   Collections.singletonList("refused")),
           "failure message (refused)");

        System.out.println("\nALL " + checks + " CHECKS PASSED");
    }
}
