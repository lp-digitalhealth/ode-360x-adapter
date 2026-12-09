package net.oralhealthalliance.ode.arex;

import com.fasterxml.jackson.databind.ObjectMapper;
import java.util.Map;

/** Shared Jackson mapper and small helpers. */
public final class Json {
    public static final ObjectMapper MAPPER = new ObjectMapper();
    private Json() {}

    public static String write(Object o) {
        try { return MAPPER.writeValueAsString(o); }
        catch (Exception e) { throw new IllegalStateException(e); }
    }

    @SuppressWarnings("unchecked")
    public static Map<String, Object> readMap(byte[] b) throws java.io.IOException {
        return MAPPER.readValue(b, Map.class);
    }
}
