# RC76 — the VPN comes back by itself after a drop

Operator report: the VPN of Content Tool switched off, did not come back, and rewriting stopped.

A short internet outage dropped the VPN connection. The next request found the link dead, closed it, and then the application did not try the VPN again for 90 seconds. During this pause every request went directly to OpenRouter, which refuses direct connections from the operator's network with HTTP 403. Ten requests failed that way within 45 seconds, with a message about denied access.

RC76 reconnects inside the request that finds the link dead and then sends that request. Nothing of it had been sent before, so nothing is paid twice; a request that had already been sent is never repeated. The pause of 90 seconds remains after a failed attempt to connect. Only while the computer itself is offline after a working connection, the application looks again after 15 seconds.

While the VPN connects, the line under the current operation says so. If the VPN is not back yet, the editor says that and names the seconds to wait, instead of reporting denied access, and does not try other models over the same route. A refusal that comes from OpenRouter itself keeps its meaning.

The VPN is still brought up by the first request that needs it, not while the application is idle. The choice of VPN servers, API key, models, budget, publishing and media are unchanged. The same fix is in Telegram Autopilot 2.4.35.
