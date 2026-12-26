package net.oralhealthalliance.ode.plugins;

import net.oralhealthalliance.ode.ports.IheCodec;
import net.oralhealthalliance.ode.ports.InboundEnvelope;
import net.oralhealthalliance.ode.ports.OutboundEnvelope;

/** This code is not a 360X bridge: it refuses every 360X message, with the reason. See java/README.md. */
public final class Refuse360xCodec implements IheCodec {
    public static final String REASON = "The Java code does not read or write 360X messages. "
        + "Use the Python bridge (python/). Nothing was read, sent or written.";

    @Override public InboundEnvelope unpack(Object raw) { throw new UnsupportedOperationException(REASON); }
    @Override public Object pack(OutboundEnvelope envelope) { throw new UnsupportedOperationException(REASON); }
}
