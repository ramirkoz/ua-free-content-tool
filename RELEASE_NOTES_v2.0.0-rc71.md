# 2.0.0-rc71 — integrated free VPN candidate

- Native Windows SSTP with automatic discovery of volunteer VPN Gate relays, country/quality preference and ordinary HTTPS qualification before any OpenRouter API request. No subscription, separately installed VPN client, or user-entered server credentials.
- Temporary current-user split-tunnel profile, high-metric active route, interface-bound TLS, automatic closure and crash guardian. Windows may show its normal UAC consent if active-route creation requires it; refusing consent leaves the existing network path unchanged. No trusted roots, firewall rules or drivers are modified.
- Exactly the existing selected OpenRouter backend, model, editorial and budget behavior; no paid request replay or alternate provider. Successful unauthenticated public /models on a Windows CI relay is not proof of authenticated generation on the operator's PC. Candidate acceptance requires real operator rewrite with existing settings. Extract separately; do not overwrite or delete existing Data.
- No automatic release promotion or source merge. Artifact generated with the embedded route enabled only after native candidate checks.
