# P8 post-stage learning

`cxo learning refresh` derives project-scoped, compact advisory profiles from
stored benchmark, captured-stage, local-run, and linked route outcomes. It
never sends a prompt or executes a provider.

Benchmark model attempts use their P7B effective status: a successful
revalidation turns the effective result into PASS while preserving the raw
stored result; infrastructure errors without model-run evidence are excluded.
One run always remains one evidence key, even when it has revalidations.

Measured work proxy is `max(input_tokens - cached_input_tokens, 0) +
output_tokens + reasoning_output_tokens`. A missing required token field makes
the proxy unavailable; it does not become zero. Proxy is neither price nor
Codex-credit consumption.

A preference is provisional only when both tiers have success rate at least
0.90, neither has a genuine recent failure, at least three frozen comparable
successful cases have complete telemetry, the preferred tier has at least 10%
lower aggregate proxy, and it wins at least two thirds of those cases. Strong
requires at least five cases and a win in every matched case. All other states
are `insufficient`.

The preference is always shadow/advisory metadata. It cannot change a P6A
baseline, adaptive or effective tier, safety floor, provider availability, or
execution mode.
