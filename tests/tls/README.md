# Test-only TLS fixture

These DER files contain a synthetic CA certificate, localhost server certificate, and the server's intentionally non-secret fixture key. They are referenced only by the engine's cfg(test) module. No runtime trust-store override is exposed by the CLI; the test client explicitly trusts the synthetic fixture CA. Never install this CA or use the key in production.
