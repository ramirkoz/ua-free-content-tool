# RC69 candidate — OpenRouter local proxy

Optional application-only proxy mode using the official Cloudflare WARP Windows client. This is not a bundled VPN engine. One-time WARP installation, acceptance of its terms and configuration of Local proxy on TCP 40000 are required. Official documentation: https://developers.cloudflare.com/warp-client/warp-modes/ and https://developers.cloudflare.com/warp-client/get-started/windows/.

After installation, WARP Preferences > Advanced > Configure Proxy, set port 40000, select Local proxy and connect. Start Content Tool using START_OpenRouter_WARP.cmd and select OpenRouter as active backend. Normal EXE starts in the original direct mode. No automatic fallback, no global proxy changes, no changes to TLS verification. Only key, models and chat/completions on the official HTTPS host use the local proxy. A server denial remains a denial. Use only if permitted by the service and organization.

RC68 UI changes preserved. No claim that WARP resolves the observed 403; Windows and live acceptance pending. Do not install on working tonykoz-1. No bundled third-party VPN binary or Data.
