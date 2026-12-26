package net.oralhealthalliance.ode.plugins;

import java.security.PrivateKey;
import java.time.Clock;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.function.Function;
import net.oralhealthalliance.ode.arex.ArexFetcher;
import net.oralhealthalliance.ode.arex.ArexServer;
import net.oralhealthalliance.ode.arex.Jwk;
import net.oralhealthalliance.ode.ports.ContentPublisher;
import net.oralhealthalliance.ode.ports.PublishObject;
import net.oralhealthalliance.ode.ports.PublishedManifest;

/**
 * Name -> factory registry, by kind. Config is a flat map using the spec's setting names
 * (ode_native_base_url, ode_native_bearer_token, ode_delivery, ode_use_case, dry_run,
 * bridge_public_base_url, arex_client_id, arex_private_key (PKCS#8 PEM), arex_key_id,
 * arex_allow_insecure_targets, arex_manifest_ttl_days, request_timeout_seconds).
 * Built in: fhir {generic-r4, ohia-test-server}; content-fetcher {arex}; content-publisher {arex-server, none}.
 * codec {json-envelope, xdm-zip}: both refuse every 360X message.
 * Not built in Java yet: fhir onyx/medplum, transports.
 */
public final class PluginRegistry {
    public static final String FHIR = "fhir", FETCHER = "content-fetcher", PUBLISHER = "content-publisher", CODEC = "codec";

    private final Map<String, Map<String, Function<Map<String, String>, Object>>> reg = new TreeMap<>();

    public PluginRegistry register(String kind, String name, Function<Map<String, String>, Object> factory) {
        reg.computeIfAbsent(kind, k -> new TreeMap<>()).put(name, factory);
        return this;
    }

    public List<String> available(String kind) { return List.copyOf(reg.getOrDefault(kind, Map.of()).keySet()); }

    @SuppressWarnings("unchecked")
    public <T> T create(String kind, String name, Map<String, String> config) {
        Function<Map<String, String>, Object> f = reg.getOrDefault(kind, Map.of()).get(name);
        if (f == null) throw new IllegalArgumentException("unknown plugin " + kind + "/" + name + "; available: " + available(kind));
        return (T) f.apply(config);
    }

    /** ODE_ADAPTER_* environment variables mapped to the setting names above. */
    public static Map<String, String> fromEnv(Map<String, String> env) {
        Map<String, String> m = new TreeMap<>();
        String[][] names = {
            {"ODE_ADAPTER_ODE_BASE_URL", "ode_native_base_url"}, {"ODE_ADAPTER_ODE_BEARER_TOKEN", "ode_native_bearer_token"},
            {"ODE_ADAPTER_ODE_DELIVERY", "ode_delivery"}, {"ODE_ADAPTER_ODE_USE_CASE", "ode_use_case"},
            {"ODE_ADAPTER_DRY_RUN", "dry_run"}};
        for (String[] n : names) if (env.get(n[0]) != null) m.put(n[1], env.get(n[0]));
        return m;
    }

    public static PluginRegistry withBuiltins() {
        PluginRegistry r = new PluginRegistry();
        r.register(FHIR, "generic-r4", c -> new GenericR4Backend(c.get("ode_native_base_url"), bool(c, "dry_run"), timeout(c)));
        r.register(FHIR, "ohia-test-server", c -> new OhiaTestServerBackend(c.get("ode_native_base_url"),
            c.get("ode_native_bearer_token"),
            OhiaTestServerBackend.Delivery.valueOf(c.getOrDefault("ode_delivery", "receive").toUpperCase()),
            c.getOrDefault("ode_use_case", "uc03"), bool(c, "dry_run"), timeout(c)));
        for (String name : List.of("json-envelope", "xdm-zip")) r.register(CODEC, name, c -> new Refuse360xCodec());
        r.register(FETCHER, "arex", c -> {
            try {
                String id = c.get("arex_client_id");
                PrivateKey key = Jwk.privateKeyFromPem(c.get("arex_private_key"));
                return new ArexFetcher(id, key, c.getOrDefault("arex_key_id", id), bool(c, "arex_allow_insecure_targets"), timeout(c));
            } catch (Exception e) {
                throw new IllegalArgumentException("arex fetcher needs arex_client_id and a PKCS#8 PEM arex_private_key");
            }
        });
        r.register(PUBLISHER, "arex-server", c -> new ArexServer(c.get("bridge_public_base_url"), null,
            Integer.parseInt(c.getOrDefault("arex_manifest_ttl_days", "30")), Clock.systemUTC()));
        r.register(PUBLISHER, "none", c -> new ContentPublisher() {
            @Override public PublishedManifest publish(String referralId, String org, String receiver, List<PublishObject> objects) {
                throw new UnsupportedOperationException("publisher 'none': inline attachments only");
            }
            @Override public void retract(String manifestId) { }
        });
        return r;
    }

    private static boolean bool(Map<String, String> c, String k) { return Boolean.parseBoolean(c.getOrDefault(k, "false")); }
    private static Duration timeout(Map<String, String> c) {
        return Duration.ofSeconds(Long.parseLong(c.getOrDefault("request_timeout_seconds", "30")));
    }
}
