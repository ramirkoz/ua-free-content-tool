# Content Tool 2.0.0-rc66

- OpenRouter model catalog requests now use the configured API key on the official HTTPS endpoint.
- Manual diagnostics verify GET /key, then live catalog, then a bounded generation. Catalog denial is distinguished from key denial and generation failure.
- Metadata events are visible in existing sanitized supervisor telemetry even when no generation occurs. No raw metadata bodies or credentials are logged.
- Retain last verified catalog for transient network/response failures only, with a short refresh interval; explicit 401/403/429 stops, without fallback to a different model or backend. No change to privacy, budget, generation routing or publishing.
- Live access from the affected Windows machine must still be confirmed; an upstream policy refusal cannot be repaired locally.
