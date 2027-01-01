package com.lynvia.app;

/**
 * Plain-JVM tests for AudioLogic (speaker jitter/seq decisions).
 * Run:  javac -encoding UTF-8 -d /tmp/lynvia-test \
 *         app/src/main/java/com/lynvia/app/AudioLogic.java \
 *         tests/AudioLogicTest.java
 *       java -cp /tmp/lynvia-test com.lynvia.app.AudioLogicTest
 * Exits non-zero on the first failed check.
 */
public final class AudioLogicTest {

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
        // ---- frame duration: 48 kHz stereo s16le = 192 B/ms ----
        eq(10, AudioLogic.frameMs(1920), "low-mode 10ms frame");
        eq(20, AudioLogic.frameMs(3840), "quality-mode 20ms frame");
        eq(1, AudioLogic.frameMs(0), "empty payload floors at 1ms");

        // ---- seq restart vs late ----
        eq(false, AudioLogic.isSeqRestart(-1, 0), "no expectation yet: not a restart");
        eq(false, AudioLogic.isSeqRestart(100, 99), "one frame behind: late, not restart");
        eq(true, AudioLogic.isLate(100, 99), "one frame behind is late");
        eq(false, AudioLogic.isLate(100, 100), "expected frame is not late");
        eq(false, AudioLogic.isLate(100, 101), "future frame is not late");
        eq(true, AudioLogic.isSeqRestart(5000, 0), "host restarted seq at 0");
        eq(false, AudioLogic.isLate(5000, 0), "restart frame must not be dropped as late");
        eq(false, AudioLogic.isSeqRestart(500, 0), "exactly 500 behind: still late");
        eq(true, AudioLogic.isSeqRestart(501, 0), "501 behind: restart");

        // ---- priming ----
        eq(false, AudioLogic.shouldPrime(0, 30, 1000), "nothing buffered: never prime");
        eq(false, AudioLogic.shouldPrime(20, 30, 10), "below target, fresh: wait");
        eq(true, AudioLogic.shouldPrime(30, 30, 0), "target buffered: prime");
        eq(true, AudioLogic.shouldPrime(10, 30, 81), "sparse burst waited >80ms: prime");
        eq(false, AudioLogic.shouldPrime(10, 120, 80), "quality target, 80ms: still wait");
        eq(true, AudioLogic.shouldPrime(120, 120, 0), "quality target buffered: prime");

        System.out.println("\nALL " + checks + " AUDIO LOGIC CHECKS PASSED");
    }
}
