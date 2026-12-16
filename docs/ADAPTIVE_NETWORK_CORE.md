# Adaptive Network Core — implementation checkpoint 2026-12-15

Status: phase 1 / draft, not deployed. Owner approved autonomous networking for
Content Tool and Autopilot, including two independent Content Tool installations.

## Architecture
Each Portable embeds an identical versioned policy module. No product requires
another product or its Data. Per-service direct-first health probes, an
explicitly authorized isolated secure transport for genuine connectivity
failures, monotonic cooldowns, periodic direct recovery, and sanitized
telemetry. No automatic tunnel activation on 401/403, quota, upstream refusal,
TLS failure or ambiguous error. Never replay a paid completion or Telegram
publication after ambiguous transmission. No global system VPN changes.

## Evidence
RC69 DESKTOP installed since 2026-12-06; 7 Dec snapshots show four recorded
OpenRouter responses interleaved with unavailable local WARP proxy. 15 Dec
15:24 snapshot: RC69 alive, AI Router active, zero OpenRouter requests today,
four recorded month requests, repeated access_denied 403. RC67 tonykoz-1 last
verified 14 Dec 12:40. Autopilot 2.4.22 15 Dec 17:18 events show Groq recovery,
intermittent OpenRouter 403 and successful other probes. No proof of blanket
network block or successful continuous WARP operation.

## Phases / gates
1. Pure shared policy module and deterministic regression tests, identical
   source blobs in both repositories; no production wiring in phase 1.
2. Integrate authenticated bounded synthetic probes and route-aware transport
   adapters. Verify explicit route authorization; official WARP local proxy
   is an external dependency requiring approved installation/enrollment.
   Existing RC69 launcher preserved until replacement accepted. No implicit
   enabling of a global tunnel. Shared per-host lease / ownership protocol
   before automatic disconnect; never disconnect externally owned transport.
3. Windows lifecycle: signed installation, first-use consent/admin gate where
   required, verified local proxy mode, independent apps, no startup blocking,
   service health checks, network change invalidation, bounded retry, no
   plaintext credential logging. No claim of zero-install VPN.
4. Runtime queue recovery and no duplicate paid/publication requests, test
   both apps separately and concurrently, both Content Tool hosts, multiple
   networks, tunnel failure, direct restoration and 403/429/TLS denials.
5. Native package QA, exact source/artifact sync, owner acceptance, preserve
   private Autopilot editorial model, backup existing Data; do not merge or
   promote before gates. No editorial/budget/model changes.

OpenRouter explicit security policy denial remains unresolved; contact provider
with sanitized diagnostics rather than circumvent authorization. No live
settings or user Data changed in phase 1. Base: Content Tool RC69 main
a5f2d6bf40109f7793a0fa22c75cac3e52ae810d; Autopilot candidate PR #370
bf4cefa2ff0aa1c3ba11be292e2615f13494ae5a (existing CI failures must be resolved).

## Phase 2A — route adapter, 15 December 2026
- Exact official OpenRouter HTTPS endpoints only; preflight is an anonymous bounded GET /models, no content or credential. Explicit provisioned local-proxy authorization (UA_FREE_APPROVED_LOCAL_PROXY=1), never implied by HTTP denial. Actual request sent once, no route replay. No global VPN mutation. Direct legacy path remains unchanged without provisioned authorization; RC69 explicit launcher retained.
- Typed pre-connect reachability errors only, excluding TLS/protocol/ambiguous send. Local proxy remains external and must already be installed, authorized, and available. This phase does NOT start/stop WARP, install it or verify Windows service ownership. No automatic provisioning yet. Only OpenRouter integrated; other providers unchanged.
- Autopilot V2 provider API uses a dedicated one-request adaptive branch when authorized; catalog uses the same network adapter. CI push trigger for feature branch added to existing source/Windows gate; full suite not weakened. Existing PR #370 failures are inherited and remain a release blocker.
- Shared policy and route adapter vendored identically; full host lifecycle, consent, signed provisioning, dual-process lease, network-change integration, health/queue integration, UI, Windows native acceptance remain gated. No live Data, key, provider settings, budgets or publication changes; no version bump.

## Phase 2B — managed transport lifecycle (draft)
- Shared Windows kernel mutex serializes authorized local-transport activation across applications; abandoned lock recovery provided by OS. Explicit managed deployment authorization is required in addition to existing proxy authorization. Strict fixed installed CLI location, Authenticode publisher check, verified local-only mode and port, bounded subprocess calls, no shell/PATH search, no mode change, no elevation/installation/enrollment/TOS acceptance.
- Only actual direct connectivity failure can initiate an authorized secure probe. No activation for HTTP access denial, quota, TLS or unknown errors. Already running external service is not restarted or disconnected. Actual API probe remains mandatory after port readiness. No automatic OS-level disconnect until exclusive ownership can be established; direct route restores without proxy use.
- Cloudflare One official local proxy documentation specifies a 10-second request limit and MASQUE/UDP requirement. Therefore managed WARP is not yet approved for long paid completions; the adapter holds secure POSTs over 10 seconds instead of submitting potentially billable requests with uncertain completion. Legacy explicit RC69 launcher untouched. Need validated alternate long-running transport or proven product-specific capability before release.
- Official references: https://developers.cloudflare.com/cloudflare-one/troubleshooting/warp-client/ ; https://developers.cloudflare.com/cloudflare-one/team-and-resources/devices/cloudflare-one-client/configure/modes/ ; https://developers.cloudflare.com/warp-client/get-started/windows/
- No live Windows execution, no package bump, no install or active tunnel mutation. Provisioning flags are deployment-time gates, not final UX. Native CLI output/signature/port ownership, cross-user coordination, long-call acceptance, and complete health/queue integration remain open.

## Phase 2C — machine policy and capability admission (draft, 15 Dec 2026)
- Shared read-only HKLM\\SOFTWARE\\UA FREE\\AdaptiveNetwork (64-bit view) schema 1.
  Values: Schema/Enabled/Port DWORD (1/1/40000), Transport REG_SZ WARP_LOCAL
  or EXTERNAL_LOCAL. Missing/disabled/malformed profile fails closed; explicit
  machine policy overrides legacy process environment. Installer/admin owns
  machine-wide authorization; no per-app setting, no cross-product Data.
- No implicit enrollment or installer execution. Machine profile is NOT a
  deployed installer; signed provisioning and native acceptance remain open.
- Cloudflare One local proxy has a documented 10s request limit. No paid
  completion over managed OR unknown external local proxy is qualified.
  Capability admission happens before secure startup/probe for completions;
  direct route preserved when available. No fabricated alternate egress.
  Long-run approved transport/endpoint and measured qualification still needed.
- Existing RC69 manual launcher is legacy compatibility only; not evidence
  of capability. It must not become the AUTO default.
- Read-only sanitized adaptive route/lifecycle/profile status in both supervisors.
  Do not block telemetry on the lifecycle lock. No live changes.
- Phase 2B Content Tool Windows CI 49580952266 SUCCESS. Historical RC54–60
  gates failed; Autopilot 49580924970 regression failures remain unresolved.
  New tests/CI are not passed until observed. No version/package promotion.

## Phase 2D — long-request capability and automatic direct self-test (draft)
- Cloudflare One local proxy documented 10-second limit reconfirmed. Ordinary
  WARP and unqualified external local proxy remain metadata-only.
- Optional administrator-provisioned EXTERNAL_QUALIFIED profile (schema 2,
  loopback port 40000, MaxRequestSeconds DWORD 30–600, QualifiedUntilUtc
  DWORD epoch, future at most 30 days). Admission requires explicit valid
  capability at dispatch. It represents administrator qualification, NOT
  live verification by our software. No service or qualifying endpoint has
  been provisioned by this change. Existing external transport is not
  started/stopped by either app.
- Automatic non-billable authenticated GET /api/v1/key direct self-test in
  both supervisors, even when no proxy is configured. Single worker per
  application, key-change generation fencing, sanitized status only,
  300s normal/900s access or quota retry. No credentials or response body in
  telemetry. No alternate route activated by the self-test. No replay.
- Official references: https://openrouter.ai/docs/api/api-reference/api-keys/get-current-key
  https://developers.cloudflare.com/cloudflare-one/team-and-resources/devices/cloudflare-one-client/configure/modes/
  https://github.com/OpenRouterTeam/docs/blob/main/api_reference/errors-and-debugging.mdx
- Phase 2C Content Tool Windows CI 49584016256 and Logic CI 49584016282 PASS;
  historical gates still fail. Autopilot 49584075589 FAILED; prior 9 editorial
  contract failures are not relaxed. No installer, live test, release or
  production change. Remaining genuine dependency: authorized working
  long-request egress transport, Windows installation/ownership and live
  route qualification; explicit OpenRouter 403 requires provider resolution.

## Embedded HTTPS gateway — implementation checkpoint 15 Dec 2026
Owner clarified one Windows PC is sufficient for live acceptance; universal
packages, no separate VPN client, no per-product network settings. Diagnostic
report 2026-12-15T17:30:11Z confirmed public /models HTTP 403 (259 ms), no
discovered WARP CLI/local proxy/profile. Geographic IP misclassification is
the owner's plausible explanation, not a verified provider determination.

Add native HTTPS CONNECT client (urllib3 2.8.1), separate validated TLS contexts
for gateway and official API, client mTLS only to gateway; no TLS termination
of OpenRouter payload at gateway, no OS VPN/service, no redirect/retry, no
arbitrary hosts. Machine schema 3 HTTPS_GATEWAY (Port 443) requires explicit
admin approval, named HTTPS gateway URL, distinct PEM client cert/key paths,
capability 30–600 s and expiry <=30 days. Provisioned cert/key stay outside
source, Data and packages, with appropriate ACLs. This is a deployment
contract, not proof a gateway is available or provider-authorized. Both
products keep independent embedded clients; no local transport is needed
for this profile. Existing WARP mode retained as legacy compatibility.
Only previously admitted connectivity failures can choose approved transport;
a returned HTTP 403 stays denied. Obtain provider confirmation/correction of
mistaken region before treating a regional refusal as authorized access.
No endpoint, certificates, server, installer, provider approval or live
gateway qualification supplied; no automatic switch on explicit refusal.
Do not deploy or promote before actual authorized gateway and CI acceptance.
Reference: https://urllib3.readthedocs.io/en/stable/advanced-usage.html
Security: https://github.com/urllib3/urllib3/security/advisories/GHSA-8988-9cw3-xx77

## Embedded transport ownership — live RC70 correction
- The application-side tunnel client is already embedded in content_agent/https_gateway.py, with transport_profile.py, adaptive_transport.py, network.py and network_selftest.py. The user launches Content Tool only. No separate Windows client, launcher, VPN installation or system routing changes are required by this design.
- Live RC70 20:40:59: OpenRouter selected, three rewrite failures, 403, no generation request, profile DIRECT/NOT_PROVISIONED, selftest NOT_TESTED. Actual ResilientSupervisorRuntime overrides base run_once and had skipped the scheduling hook. Correct the live entrypoint; only selected OpenRouter schedules key-health probe, other backends clear it; existing worker cooldown/single-flight preserved. No paid requests or switch of AI provider.
- The Go server candidate is developer-side infrastructure, not another end-user application. Running or embedding that server on the same PC cannot provide a different external network path. The source/client architecture is integrated, but no remote endpoint or enrollment service is provisioned and no authorization to use a different route after a policy refusal is established. This change does not fix the observed 403 and must not be advertised as a working VPN release. No operator-side setup requested.
