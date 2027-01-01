package com.lynvia.app;

import java.util.ArrayList;
import java.util.Collection;
import java.util.List;

/**
 * Pure IP candidate logic (protocol v1.1) — no Android dependencies so it can
 * be unit-tested on a plain JVM (see android/tests/IpCandidatesTest.java).
 *
 * Classification: LAN = RFC1918 (192.168/16, 10/8, 172.16/12),
 * Tailscale = 100.64/10 (CGNAT), everything else = other.
 * Candidate order everywhere: LAN first, then Tailscale, then other;
 * stable within a class so the sender's order is preserved.
 */
public final class IpCandidates {

    public static final int LAN = 0;
    public static final int TAILSCALE = 1;
    public static final int OTHER = 2;

    private IpCandidates() {}

    /** Parse "a.b.c.d" into 4 octets, or null if not a plain IPv4 literal. */
    public static int[] parseIpv4(String ip) {
        if (ip == null) return null;
        String s = ip.trim();
        String[] parts = s.split("\\.", -1);
        if (parts.length != 4) return null;
        int[] out = new int[4];
        for (int i = 0; i < 4; i++) {
            String p = parts[i];
            if (p.isEmpty() || p.length() > 3) return null;
            for (int j = 0; j < p.length(); j++) {
                if (!Character.isDigit(p.charAt(j))) return null;
            }
            try {
                out[i] = Integer.parseInt(p);
            } catch (NumberFormatException e) {
                return null;
            }
            if (out[i] < 0 || out[i] > 255) return null;
        }
        return out;
    }

    public static boolean isIpv4(String ip) {
        return parseIpv4(ip) != null;
    }

    /** LAN / TAILSCALE / OTHER for an IPv4 literal (OTHER if unparseable). */
    public static int classify(String ip) {
        int[] o = parseIpv4(ip);
        if (o == null) return OTHER;
        if (o[0] == 192 && o[1] == 168) return LAN;
        if (o[0] == 10) return LAN;
        if (o[0] == 172 && o[1] >= 16 && o[1] <= 31) return LAN;
        if (o[0] == 100 && o[1] >= 64 && o[1] <= 127) return TAILSCALE;
        return OTHER;
    }

    /** "LAN" | "Tailscale" | "Other" — the via label shown in the UI. */
    public static String viaLabel(String ip) {
        switch (classify(ip)) {
            case LAN: return "LAN";
            case TAILSCALE: return "Tailscale";
            default: return "Other";
        }
    }

    /**
     * Dedupe (keeping first occurrence), drop blanks/non-IPv4, then stable
     * sort LAN -> Tailscale -> other.
     */
    public static List<String> order(Collection<String> ips) {
        List<String> clean = new ArrayList<>();
        if (ips != null) {
            for (String ip : ips) {
                if (ip == null) continue;
                String s = ip.trim();
                if (!isIpv4(s)) continue;
                if (!clean.contains(s)) clean.add(s);
            }
        }
        // stable sort by class rank only
        clean.sort((a, b) -> Integer.compare(classify(a), classify(b)));
        return clean;
    }

    /** Merge several candidate sources, then order LAN-first. */
    @SafeVarargs
    public static List<String> mergeOrdered(Collection<String>... sources) {
        List<String> all = new ArrayList<>();
        if (sources != null) {
            for (Collection<String> src : sources) {
                if (src != null) all.addAll(src);
            }
        }
        return order(all);
    }

    /**
     * Manual entry rule: the address the user typed (or the QR/display
     * address) is tried FIRST, then the remaining known candidates in
     * LAN-first order. Never dead-ends on the single entered IP.
     */
    public static List<String> enteredFirst(String entered, Collection<String> known) {
        List<String> out = new ArrayList<>();
        if (entered != null && isIpv4(entered.trim())) out.add(entered.trim());
        for (String ip : order(known)) {
            if (!out.contains(ip)) out.add(ip);
        }
        return out;
    }

    /**
     * Discovery rule: the UDP packet SOURCE address is the primary candidate
     * — that path provably works, since the announcement arrived from it.
     * Announced addresses are only fallbacks after it. (A PC with a
     * VirtualBox host-only adapter may announce 192.168.56.1 while its real
     * Wi-Fi address, seen as the packet source, is the reachable one;
     * LAN-first ordering alone cannot fix that, both are RFC1918.)
     */
    public static List<String> sourceFirst(String sourceIp, Collection<String> announced) {
        return enteredFirst(sourceIp, announced);
    }

    /** Parse a comma-separated candidate list (QR "ips" param / prefs). */
    public static List<String> parseCsv(String csv) {
        List<String> out = new ArrayList<>();
        if (csv == null) return out;
        for (String part : csv.split(",")) {
            String s = part.trim();
            if (isIpv4(s) && !out.contains(s)) out.add(s);
        }
        return out;
    }

    public static String toCsv(Collection<String> ips) {
        StringBuilder sb = new StringBuilder();
        if (ips != null) {
            for (String ip : ips) {
                if (ip == null || !isIpv4(ip.trim())) continue;
                if (sb.length() > 0) sb.append(',');
                sb.append(ip.trim());
            }
        }
        return sb.toString();
    }

    /** First LAN candidate if any, else first candidate, else null. */
    public static String preferred(List<String> ordered) {
        if (ordered == null || ordered.isEmpty()) return null;
        for (String ip : ordered) {
            if (classify(ip) == LAN) return ip;
        }
        return ordered.get(0);
    }

    /**
     * Human failure line for one candidate, e.g. "192.168.1.5 (timeout)".
     * result is one of: timeout, refused, unreachable, no_reply, closed,
     * error.
     */
    public static String failurePart(String ip, String result) {
        String label;
        switch (result == null ? "" : result) {
            case "timeout": label = "timeout"; break;
            case "refused": label = "connection refused — Lynvia Host not running there"; break;
            case "unreachable": label = "unreachable"; break;
            case "no_reply": label = "connected but no reply"; break;
            case "closed": label = "connection closed"; break;
            default: label = "error"; break;
        }
        return ip + " (" + label + ")";
    }

    /**
     * Full readable failure message listing every candidate that was tried,
     * e.g. "Could not reach PC at 192.168.1.5 (timeout) or 100.64.1.20
     * (timeout). Check Lynvia is running on the PC and both are on the same
     * Wi-Fi or Tailscale."
     */
    public static String failureMessage(List<String> triedIps, List<String> results) {
        List<String> parts = new ArrayList<>();
        if (triedIps != null) {
            for (int i = 0; i < triedIps.size(); i++) {
                String r = (results != null && i < results.size()) ? results.get(i) : "error";
                parts.add(failurePart(triedIps.get(i), r));
            }
        }
        StringBuilder sb = new StringBuilder("Could not reach PC");
        if (!parts.isEmpty()) {
            sb.append(" at ");
            for (int i = 0; i < parts.size(); i++) {
                if (i > 0) sb.append(i == parts.size() - 1 ? " or " : ", ");
                sb.append(parts.get(i));
            }
        }
        sb.append(". Check Lynvia is running on the PC and both are on the "
                + "same Wi-Fi or Tailscale.");
        return sb.toString();
    }
}
