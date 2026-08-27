# Controlled benchmark evidence

This document summarizes the first controlled CXO model-tier calibration. It contains aggregate, sanitized evidence only.

## Question

For small bounded-coding tasks at Medium reasoning effort, which configured Codex tier completed the same verified work with less measured token work and latency: Luna or Terra?

## Design

Three benchmark cases were frozen before execution. For every Luna–Terra pair, CXO held constant:

- project;
- task class (`bounded-coding`);
- prompt hash;
- starting Git commit;
- reasoning effort (`medium`);
- deterministic acceptance commands;
- allowed-file policy;
- timeout;
- isolated disposable-worktree execution.

A result counted as successful only when the model process completed and every mandatory acceptance check passed.

One Luna run whose initial acceptance imported from the wrong editable checkout was preserved as raw `FAIL`, fixed with a zero-model revalidation overlay, and learned as effective `PASS`. The raw audit history remains immutable.

## Measured work proxy

CXO uses this transparent proxy when all required token fields are observed:

```text
uncached_input = max(input_tokens - cached_input_tokens, 0)
work_proxy = uncached_input + output_tokens + reasoning_output_tokens
```

Cached input is excluded. The proxy is not price, monetary cost, weekly allowance, or Codex credits.

## Results

| Metric, 3 matched cases | Luna | Terra | Terra change |
|---|---:|---:|---:|
| Effective passes | 3/3 | 3/3 | tie |
| Duration | 256.126 s | 145.452 s | **−43.2%** |
| Total input | 414,665 | 320,273 | **−22.8%** |
| Cached input | 333,312 | 268,544 | −19.4% |
| Uncached input | 81,353 | 51,729 | **−36.4%** |
| Output | 8,224 | 5,119 | **−37.8%** |
| Reasoning output | 2,216 | 1,501 | **−32.3%** |
| Work proxy | 91,793 | 58,349 | **−36.4%** |

Terra had lower work proxy and lower elapsed time in all three matched cases.

## Interpretation

CXO records a **provisional** learned preference for `codex-terra` over `codex-luna` for comparable `bounded-coding` work at Medium effort.

The preference is advisory only. It does not:

- alter the baseline or effective route;
- lower a safety floor;
- enable a provider;
- apply to High or Low effort;
- apply to unrelated task classes;
- prove lower Codex credits or monetary cost.

## Limitations

- Only three matched cases were used.
- The tasks were small bounded-coding cases in one repository.
- Both tiers passed all cases, so the evidence compares measured work and latency, not a quality difference.
- `actual_model` was not emitted in the observed JSON telemetry; configured model IDs are retained separately and no missing telemetry is inferred.
- More task classes and at least five matched cases would be required for strong confidence under the current policy.
