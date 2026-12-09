package net.oralhealthalliance.ode.ports;

import java.util.Arrays;

/**
 * Outcome for one entry. {@code status}: saved | digest-mismatch | size-mismatch | refused |
 * not-pulled | http-&lt;status&gt;. {@code bytes} is non-null only when {@code status} is
 * {@code saved} (size and SHA-256 verified). {@code contentType} is classified from the bytes.
 */
public record PulledObject(String entryId, String status, String contentType, long size,
                           String sha256, byte[] bytes) {
    @Override public String toString() {
        return "PulledObject[" + entryId + ", " + status + ", " + contentType + ", " + size + "]";
    }
    @Override public boolean equals(Object o) {
        return o instanceof PulledObject p && entryId.equals(p.entryId) && status.equals(p.status)
            && Arrays.equals(bytes, p.bytes);
    }
    @Override public int hashCode() { return entryId.hashCode(); }
}
