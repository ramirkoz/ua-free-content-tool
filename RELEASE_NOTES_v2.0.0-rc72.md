# RC72 — correct native VPN consent and route admission

RC71 live on tonykoz-1 reported VPN_PERMISSION_DECLINED after operator confirmed Windows UAC; zero actual generation requests. RC71 conflated every launch/child failure with cancellation and trusted the elevated PowerShell object's exit code. The actual host-specific native failure was not retained.

RC72 invokes the signed Windows PowerShell via the native ShellExecuteEx RunAs consent path (not a hidden elevation bypass); child console hidden, one narrow owned-interface route only. Both existing and newly created routes are read back independently of launcher/exit status. Explicit cancellation, child failure, missing route, and unverified interface are differentiated in sanitized telemetry. Modal retries across relays are suppressed after one request per discovery; failure suppresses automatic repeated UAC until restart. The ordinary direct path is unchanged when no VPN route is established. Existing OpenRouter, key, model, editorial and Data settings remain unchanged. No paid replay.

Windows candidate must exercise the actual native elevated launch on a real SSTP connection, verified route and HTTP 200, cleanup and existing QA. Actual interactive UAC approval on operator's Windows remains to be verified.
