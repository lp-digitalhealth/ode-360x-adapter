package net.oralhealthalliance.ode.ports;

import java.util.List;

/** ARex content server: publishes objects under a manifest. See spec/contract/ports.md. */
public interface ContentPublisher {
    PublishedManifest publish(String referralId, String requestingOrganization,
                              String receiverClientId, List<PublishObject> objects);

    /** Retrieval fails at once. */
    void retract(String manifestId);
}
