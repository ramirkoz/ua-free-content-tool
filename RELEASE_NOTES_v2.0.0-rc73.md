# RC73 — per-user native VPN route admission without UAC

RC72 owner workstation returned VPN_ROUTE_SETUP_FAILED / UAC_REPEAT_SUPPRESSED after the first relay failed admission and a second needed elevation. Original failure was lost. This candidate removes elevated route creation and uses Windows current-user VPN profile host routes installed at dial time, with exact route readback and bound verified TLS. Normal default IPv4 route remains unchanged. Temporary /32 routes are system-visible for the resolved public addresses of example.com and openrouter.ai while the profile is connected; other applications talking to the same shared public IPs can use that host route. The app's own TLS stays destination-validated. Profiles/routes are removed on disconnect or parent death.

Every attempted relay has its stage failure retained. Automatic bounded admission retries only occur before any provider request, independent of provider HTTP responses. No separate installed VPN, subscription, key/model/editorial setting or data migration. No paid replay.

Release acceptance requires execution under an actual non-admin Windows account of the exact packaged route, verified public API response and cleanup, plus usual package gates. Interactive operator acceptance with authenticated generation remains separate.
