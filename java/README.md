# ODE Adapter — Java

> **Do not use this for 360X.** It is not a working 360X bridge, and it refuses every 360X message. Use the Python
> bridge in [`../python`](../python). This code converts nothing: what works
> is the ARex part (sharing images) and the FHIR backends.

Java implementation (ports, two FHIR backends and the ARex pieces; no mapping engine yet).
Contract lives in `../spec/`. Build and test with Maven
(`cd java && mvn -q test`; no output means success, drop `-q` for counts). Java 17 or later.
See `STATUS.md` for exactly what exists and what was verified, and `../PROGRAM-PLAN.md`
for the roadmap.

## What is here

Package `net.oralhealthalliance.ode`:

| Package | Contents |
|---|---|
| `ports` | `FhirBackend`, `IheCodec`, `IheOutboundTransport`, envelope records, plus `ContentFetcher`, `ContentPublisher`, `PullResult`, `Finding`, `PulledObject`, `ContentEntry`, `PublishObject`, `PublishedManifest` |
| `plugins` | `PluginRegistry` (kind + name -> factory), `GenericR4Backend` (`generic-r4`), `OhiaTestServerBackend` (`ohia-test-server`), `BackendException` / `BadInputException` |
| `arex` | `ArexFetcher` (`arex`), `ArexServer` (`arex-server`, with its HTTP face), `Jwt` (RS384/ES384), `Jwk`, `TypeSniffer`, `Json` |

## Configuration (setting names from the spec)

`ode_native_base_url` (`https://<server-host>`, no `/fhir` for `ohia-test-server`),
`ode_native_bearer_token` (`<your-token>`; never logged or echoed), `ode_delivery`
(`receive` | `hie` | `store`), `ode_use_case`, `dry_run`, `bridge_public_base_url`,
`arex_client_id`, `arex_private_key` (PKCS#8 PEM), `arex_key_id`,
`arex_allow_insecure_targets` (test only), `arex_manifest_ttl_days`.
`PluginRegistry.fromEnv(System.getenv())` maps `ODE_ADAPTER_ODE_BASE_URL`,
`ODE_ADAPTER_ODE_BEARER_TOKEN`, `ODE_ADAPTER_ODE_DELIVERY`, `ODE_ADAPTER_ODE_USE_CASE` and
`ODE_ADAPTER_DRY_RUN`; the other settings are passed in the config map.

```java
var reg = PluginRegistry.withBuiltins();
FhirBackend be = reg.create(PluginRegistry.FHIR, "ohia-test-server", Map.of(
    "ode_native_base_url", "https://<server-host>", "ode_native_bearer_token", "<your-token>"));
```

## Dependencies

Runtime: `jackson-databind` 2.17.2 (JSON trees). Test: `junit-jupiter` 5.10.3.
Everything else is the JDK: `java.net.http.HttpClient`, `java.security` (RS384 / ES384 with
DER to P1363 conversion for ES384), `com.sun.net.httpserver.HttpServer`.

## Known limits

- The manifest signature is not verified (finding `SIGNATURE_NOT_VERIFIED`, as the spec requires).
- The public-address check resolves the host before the request; the JDK client resolves it
  again when connecting, so DNS rebinding between the two is not closed here. Production
  deployments should also restrict egress.
- Assertion `exp` and `nbf` allow 30 s of clock skew (as the test server does).
