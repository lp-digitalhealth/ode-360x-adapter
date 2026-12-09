package net.oralhealthalliance.ode.ports;

import java.util.List;
import java.util.Map;

/**
 * ARex content consumer. Never throws for a gap the draft leaves open: returns findings.
 * See spec/mapping/attachments.md "Pulling".
 */
public interface ContentFetcher {
    /**
     * @param embeddedManifest the manifest as it arrived in the payload (may be null); used for
     *                         MANIFEST_EXPIRED_PER_PAYLOAD / PUBLISHED_MANIFEST_DIFFERS.
     */
    PullResult pull(String manifestId, String arexBase, List<ContentEntry> entries,
                    Map<String, Object> embeddedManifest);

    default PullResult pull(String manifestId, String arexBase, List<ContentEntry> entries) {
        return pull(manifestId, arexBase, entries, null);
    }
}
