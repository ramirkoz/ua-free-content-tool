# UA FREE Content Tool 2.0.0-rc63

Targeted repair of the 06 December 2026 RC62 duplicate-search incident.

- Preserve deterministic manual-review candidates and completed AI proposals when V2 AI refuses access or is unavailable; stop the batch loop on terminal access/configuration/budget/quota failures. Keep cancellation authoritative and manual confirmation mandatory.
- Distinguish HTTP 401 authentication from HTTP 403 access denial. Never assume a specific model is at fault or log raw denial bodies. Never switch models or backends to circumvent a security policy. Existing availability fallback remains unchanged.
- Supervisor emits a local report instead of repeatedly requesting OpenRouter for 15 minutes after a recent access denial; a later successful request clears this pause. Explicit operator probes remain available.
- Repair the AI tab OpenRouter test button to call the supported probe method. Supervisor distinguishes access denials from actual model failures.
- No changes to operator Data, credentials, budget, sources, publishing, model rankings or Fact Guard. A provider denial requires resolution by the provider/account owner; local search works without claiming AI confirmation.

Acceptance: focused tests, full CI, native Windows release and operator duplicate-search acceptance. A locally assembled portable candidate reuses the verified RC62 runtime and is not an official native RC63 release.
