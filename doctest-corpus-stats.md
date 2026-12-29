# Doctest corpus validation statistics

The most important functional test of the security guardrails: every
`sage:` example in the installed SageMath library, pushed through
`preparse` + `validate_module`, asking whether this server would refuse
the mathematics Sage itself documents. Generated on every run of
`tests/test_sage_doctest_corpus.py`; counts only, never corpus text.

- Generated: 2026-12-28 11:41:28 UTC
- SageMath: 11.0 (`/home/sage/sage/local/var/lib/sage/venv-python3.14/lib/python3.14/site-packages/sage`)
- Verdict fingerprint: `2c8722e7615893b03a15e9e91756d38016fffd8294d14fa081f6bf385be4671a`

The fingerprint is a SHA-256 over every example's outcome, refusal
messages in full. It changes whenever any single verdict changes, even
when every count above stays the same.

| Metric | Value |
| --- | ---: |
| Source files | 3,204 |
| Docstrings | 60,896 |
| Examples | 440,856 |
| Accepted | 379,190 |
| Refused | 4,290 |
| Excluded (out of scope by design) | 57,196 |
| Unparsed | 180 |
| **Acceptance (in-scope)** | **98.8813%** |
| Required acceptance | 98.50% |
| Required accepted examples | 250,000 |

## Refused, by rule

In-scope mathematics a guardrail turned away, categorized by the rule
that fired. Every rule here must appear in `DELIBERATE_RULES` with a
ceiling, or `test_every_refusal_is_a_rule_we_meant_to_write` fails.

| Count | Share of in-scope | Rule |
| ---: | ---: | --- |
| 1,962 | 0.5116% | `'X' is not offered: it spawns an external program, and this server does the same mathema` |
| 1,208 | 0.3150% | `'X' is not a name this server offers` |
| 598 | 0.1559% | `Reaching into the 'X' module is not permitted, and 'X' is not offered under any other sp` |
| 215 | 0.0561% | `Reaching into the 'X' module is not permitted; name the function directly: 'X'` |
| 89 | 0.0232% | `Access through 'X' is blocked ('X' is not permitted in Sage executions)` |
| 72 | 0.0188% | `Access to 'X' is blocked: writing files is not available to caller code` |
| 48 | 0.0125% | `'X' may be called but not reached into: latex(expr) builds a string, while its attribute` |
| 38 | 0.0099% | `Call to forbidden function 'X' is blocked` |
| 23 | 0.0060% | `Call to forbidden attribute 'X' is blocked` |
| 23 | 0.0060% | `Deleting 'X' is not permitted: it is a name this server provides, and the session keeps ` |
| 11 | 0.0029% | `Import statements are disabled for Sage executions` |
| 1 | 0.0003% | `Reaching into the 'X' module is not permitted; name the function directly` |
| 1 | 0.0003% | `Reference to forbidden name 'X' is blocked` |
| 1 | 0.0003% | `Access to forbidden function 'X' is blocked` |

## Excluded, by capability

Out of scope by design: doctests using capabilities this server does
not offer (imports, persistence, filesystem, external interfaces, ...).
Counted, not asserted over, and not part of the acceptance rate.

| Count | Share of examples | Capability |
| ---: | ---: | --- |
| 28,539 | 6.4735% | `optional-tag` |
| 19,676 | 4.4631% | `import` |
| 2,300 | 0.5217% | `dunder` |
| 1,922 | 0.4360% | `persistence` |
| 1,329 | 0.3015% | `filesystem` |
| 984 | 0.2232% | `display` |
| 810 | 0.1837% | `repl-magic` |
| 752 | 0.1706% | `interfaces` |
| 726 | 0.1647% | `shell-or-eval` |
| 158 | 0.0358% | `network` |
