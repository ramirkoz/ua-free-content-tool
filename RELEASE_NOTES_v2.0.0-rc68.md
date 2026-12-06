# RC68 — responsive AI status and non-modal errors

DESKTOP RC67 telemetry at 17:16:56: Gemini OK, rewrite active 51.4 s, Tk pulse lag 35.188 s. RC65 freeze trace also captured blocking native error dialog inside UI event drain. Source defect: structured status acquired the full Router execution lock during periodic Tk refresh.

- Read-only router status snapshots do not wait for in-flight inference, write cooldown state, or perform live Codex probes. Execution serialization retained.
- Interrupted prior-process running markers are presented as interrupted, not running.
- Rewrite and OpenRouter probe errors/timeouts are non-modal; error detail and logs retained. Late results still ignored; original draft saved before rendering, and other selected groups are not overwritten.
- UI callback dispatch time-sliced.
- OpenRouter explicit HTTP 403 remains a real access denial; no bypass, automatic backend switch, key changes, model/budget/Fact Guard changes or Data migration. Root cause of external denial remains unverified.
- Affected-machine acceptance and native Windows testing required.
