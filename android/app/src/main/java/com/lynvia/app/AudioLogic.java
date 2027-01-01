package com.lynvia.app;

/**
 * Pure audio-stream decisions (no Android types) so they can be unit
 * tested on a plain JVM — see tests/AudioLogicTest.java.
 *
 * Speaker stream per PROTOCOL.md: 48 kHz stereo s16le, 10 ms frames
 * (1920 B) in low mode, 20 ms frames (3840 B) in quality mode.
 */
final class AudioLogic {

    private AudioLogic() {}

    /** Duration of one stereo s16le 48 kHz payload, in ms (min 1). */
    static int frameMs(int payloadBytes) {
        // 48000 frames/s * 2 ch * 2 B = 192000 B/s = 192 B/ms
        return Math.max(1, payloadBytes / 192);
    }

    /**
     * Host restarted its speaker stream (seq went back near zero while we
     * expected a much later frame). Without this the receiver would drop
     * every new frame as "late" until the playout watchdog fired.
     */
    static boolean isSeqRestart(long expectedSeq, long seq) {
        return expectedSeq >= 0 && seq < expectedSeq - 500;
    }

    /** Frame is older than the next frame we still need: drop it. */
    static boolean isLate(long expectedSeq, long seq) {
        return expectedSeq >= 0 && seq < expectedSeq && !isSeqRestart(expectedSeq, seq);
    }

    /**
     * Start playout when the jitter target is buffered — or when the
     * oldest frame has already waited long enough that holding it longer
     * only adds latency (sparse/short host bursts must still be heard,
     * never sit unprimed forever).
     */
    static boolean shouldPrime(int bufferedMs, int targetMs, long oldestAgeMs) {
        if (bufferedMs <= 0) return false;
        return bufferedMs >= targetMs || oldestAgeMs > 80;
    }
}
