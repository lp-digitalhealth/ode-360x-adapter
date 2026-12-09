package net.oralhealthalliance.ode.ports;

import java.util.List;

/** state is "complete" or "stopped" (then {@code stoppedBecause} is a finding code). */
public record PullResult(String state, String stoppedBecause, List<Finding> findings,
                         List<PulledObject> objects) {
    public boolean hasFinding(String code) {
        return findings.stream().anyMatch(f -> f.code().equals(code));
    }
}
