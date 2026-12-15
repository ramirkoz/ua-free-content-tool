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
