# SageMath's doctests as a syntax corpus

## Why

`test_math_coverage.py` is this project's counterweight to the security suite:
every test in `test_security_bypass.py` asserts something is *refused*, so a
policy that refused everything would pass all of them. The counterweight is a
hand-written table — roughly 19 preparser forms, 60 truths, 30 binding forms —
and it is therefore exactly as good as what somebody thought to type.

Two recent defects were forms nobody had typed. `f(x) = x^2 + 1` is the first
function definition in the Sage tutorial and it was refused for eight months,
because the preparser expands it through `__tmp__` and the dunder rule caught the
preparser's own scratch name. Nothing in 683 tests used the syntax.

SageMath's doctests are the largest body of idiomatic, known-correct Sage in
existence, written by the people who designed the language: **440,856 examples
across 3,204 source files** in 11.0. Running them through this server's
validator turns "did anyone think to test that spelling?" into a measurement.

## What is built

`tests/test_sage_doctest_corpus.py`, integration-only, 48 seconds.

It walks the installed SageMath library, extracts the `sage: ` examples from
every docstring (AST-parsed for `.py`, quote-delimited for `.pyx`), and pushes
each through `preparse` + `validate_module`. Examples are grouped **by
docstring**, and names bound by earlier examples authorise later reads — which
is what a session does, and without it ordinary code looks refused.

Seven assertions:

| test | what it protects |
|---|---|
| `test_the_corpus_is_the_whole_library` | the harvest cannot silently evaporate: floors on files, docstrings, examples, and a ceiling on unparsable ones |
| `test_this_server_accepts_the_mathematics_sagemath_documents` | the headline acceptance ratio, ≥ 98.5% |
| `test_every_refusal_is_a_rule_we_meant_to_write` | no refusal may come from a rule that is not named and capped in the file |
| `test_the_shadowing_rules_stay_emptied` | the three rules item 46 emptied of the shadowing class stay empty of it |
| `test_the_blocked_interfaces_do_not_block_the_mathematics` | every scrubbed CAS interface's computation is still reachable in-process |
| `test_the_mathematics_behind_an_import_is_still_reachable` | the 138 mathematical names that live behind an import are reachable by their public spelling |
| `test_the_imports_that_change_nothing_are_dropped_at_scale` | the import rewrite still recognises the shapes it was written for — 1,840 of 19,191 dropped, 1,819 then running |

`scripts/analyse_doctest_refusals.py` categorises the refusals by whether the
security justification holds. It is a script rather than a test because its
output is a judgement to read, not a property to assert.

## The statistics file (`doctest-corpus-stats.md`)

Every sweep writes its statistics as markdown: the headline counts and
acceptance rate against the required floor, refusals categorised by the rule
that fired, and exclusions categorised by capability. Counts only, never
corpus text — the corpus is GPL and this file travels (see the provenance
note in the test module).

The fixture writes to `$SAGEMATH_MCP_DOCTEST_STATS_FILE` (defaulting to the
temp directory, because `/workspace` is read-only for the container user);
`make integration-test` sets it, copies the file out to
`doctest-corpus-stats.md` in the repository root, bundles it into
`integration-artifacts.tar.gz`, and CI uploads it with the integration
artifacts. The file is tracked, so the refusal-by-rule breakdown is reviewable
in a pull request diff — but the *asserted* baselines stay in the test module,
where a drop fails the build; the markdown is a report, not a gate.

## Licensing and provenance

SageMath is Copyright (C) The Sage Development Team, licensed
**GPL-2.0-or-later**. This project is MIT.

The corpus is therefore **never vendored**. It is read at run time from the
SageMath installation the tests are running against, held in memory for the
duration of the sweep, and discarded. Only counts reach the assertions, which is
why every baseline in the file is a number rather than a list of snippets, and
why a failing assertion prints its examples instead of storing them.

- <https://www.sagemath.org/>
- <https://github.com/sagemath/sage>

A Sage upgrade moves the baselines. A *drop* in acceptance is the signal; refresh
by reading the report a failing assertion prints.

## What it measured (SageMath 11.0, measured 2026-12-30)

```
3,204 files, 60,896 docstrings, 440,856 examples
accepted 379,225   refused 4,255   out of scope 57,196   unparsed 180
acceptance among in-scope examples: 98.89%   (enforced floor: 98.50%)
```

A sweep of the refusals on 2026-12-22 (SageMath 10.10, 4,265 refused) found no
cheap way to accept more without offering something new. 1,961 are external
programs (`pari`, `libgap`, `singular`, `gap`, `gp`, ...). The 1,185 refused
names are led by deliberate refusals (Lisp, pickling, `lazy_import`, the
interfaces, filesystem helpers), names a doctest defines itself, and a long
tail of internal classes. Of the 810 refused module reaches
(`scripts/analyse_module_reach.py`), only 42 spell a name the server already
offers as the same object; 594 reach a name offered under no spelling, and
no vetted star-export module exports any of the most frequent of them.

The same sweep on the passagemath runtime (its own CI lane) reads 3,239 files,
434,374 examples, 363,475 accepted, 3,752 refused, 66,967 out of scope —
98.9783% — on `passagemath-standard==10.8.17`, the current pin, since item 134
(before it 363,454 and 3,773, 98.9726%: the eight more refusals than on
10.8.16 are among its new examples); 10.8.16 read 98.9737% of 434,173 with
3,765 refused, 10.8.15 98.9733% of 433,989 with the same 3,765, 10.8.14
98.9733% of 433,827 with 3,764 refused, 10.8.13 98.9730% of 433,687 with the
same 3,764, and 10.8.12 98.9725% of 433,281. The two runtimes differ in what
is *out of scope* (passagemath's modular layout tags more examples
`# needs`), not in what is refused. The committed
[`doctest-corpus-stats.md`](../doctest-corpus-stats.md) is the monolithic
report as CI last produced it, with the refusals broken down by rule.

The first measurement was 97.81%, with 8,218 refusals. Categorising those
(below) found that a third had no security justification; fixing them removed
2,960 refusals — 36% — and added two names to the allowlist. The 2026-08-15
measurement read 98.60%; the sandbox hardening of review items 49–58 then cost
~365 examples (libgap and the Pari family, priced deliberately). Item 59 won
back 702 by simulating two Sage behaviours instead of refusing them: runtime
name injection (`inject_variables`/`inject_shorthands`, whose names a session
records and a per-example sweep now models) and `attrcall` with a screened
literal attribute name. Item 60 won back a further 617 by permitting
`from <vetted> import *` for the curated clean internal modules in
`star_exports.py` — a reviewed exception to the import ban, expanded to its
screened names before validation. Items 64–65 won back the last 341 (4,277 →
3,936 refusals, 98.86% → 98.95%) by offering `set_verbose` as a no-op and
auto-declaring undeclared symbols in `evaluate_sage`. The number then held
through the deny-by-default allowlist generator rewrite and the passagemath
work, which were designed to be output-neutral and measured as such. Item 77 won
back 345 more (3,936 → 3,591 refusals, 98.95% → 99.04%) by admitting three
modules that had screened dirty for a re-exported `lazy_import` or `libgap`
alone: `sage.matroids.advanced`, `sage.combinat.matrices.latin` and
`sage.graphs.generators.distance_regular`, each Sage's own public entry point
for its area. The helper is dropped from the expansion by a per-module,
reviewed permission and stays refused everywhere else. Item 78 took a second
pass over the same ranking and won back 129 more (3,591 → 3,462 refusals,
99.04% → 99.08%) across eighteen smaller modules, none worth more than 31
examples on its own. What is left in that bucket is mostly boundaries rather
than gaps: pickle machinery, the Lisp evaluator, the external interfaces, and
names the corpus binds in a docstring's own surrounding code. Item 80 corrected
that conclusion and won back 46 more (3,462 → 3,416 refusals, 99.08% → 99.09%):
"mostly boundaries" had been read off which modules screened *clean*, and never
asked why the dirty ones were dirty. Six of them failed on a single re-exported
`lazy_import`, `pari` or `get_verbose`, which is exactly the case item 77 built
the per-module drop permission for.

**Item 81 spent 950 of them back, deliberately.** A security review found caller
code executing arbitrary Python through the `sage` module tree --
`sage.misc.lazy_import.LazyImport('os','system')('id')` ran, while the bare
`LazyImport` was correctly refused -- because the guard enumerated dangerous path
segments and ten dangerous modules had none listed. The root is now refused
outright, which is the only shape that does not fall behind the next Sage
release. 99.09% -> 98.83%, still clear of the 98.50% floor. Every one of those
examples has a direct spelling (`exp(1)`, not `sage.functions.log.exp(1)`) and
the refusal message says so, which makes this a **boundary, not a gap** -- the
same category as the external CAS interfaces.

**Item 114 spent six more, deliberately.** Six methods open the file they are
given for writing under names no prefix rule covered -- `graphviz_to_file_named`,
`latex_file`, `metapost`, `qmu_save`, `render_dimacs` and `render` -- and five of
them wrote a file through the worker. Refusing them by name costs six examples
that write a file (4,259 -> 4,265 refusals, 98.8797% -> 98.8781%); the TikZ and
figure-canvas holds of the same item act at runtime and cost the sweep nothing.

**SageMath 11.0 (2026-12-28).** With the artifacts regenerated from 11.0 (25
names more in the allowlist: Ed25519, Twisted Edwards curves, `root_sum`;
`get_include_dirs` more in the denylist; five more star-export names), the
sweep covers 440,856 examples and accepts 98.8813% of those in scope, with
4,290 refused (10.10 on 2026-12-15: 98.8781%, 4,265 of 438,124). The rule
shape is unchanged; 11.0 simply documents more. Item 134 (2026-12-30) then
stopped reading a `.sage()` called on a computed value as the `sage`
module: 35 more accepted (98.8904%, 4,255 refused), and 101 of the 139
it had refused are refused for the external program they call instead.

The acceptance ratio is **blind to the import rewrite by construction**: any
example containing an import is skipped before validation, so an import that is
now dropped never enters the count. Measured separately, 1,840 of the 19,191
examples containing an import have it dropped and 1,819 then run — the change
moves that number, not this one.

Out of scope means the example uses a capability this server does not offer:
imports (19,476 on 10.10), examples tagged `# optional`/`# needs` (29,382), persistence,
file paths, external CAS interfaces, `%` magics, network, and dunder protocol
calls. Those are classified and counted, never asserted over.

Of the original 8,218 refusals: 35.8% had a strong security justification, 29.4%
were not this server's doing (names the doctest created at run time), and **a
third had no strong justification**. Those four — `latex`, the
forbidden-global-shadows-a-local class, `operator.le`, and the REPL's `_` — were
fixed under REVIEW_ACTIONS.md items 45 and 46, along with five more found by
going through the remaining buckets by the same rule. What is left in those
buckets is five refusals in 432,878 examples — `open`, `exec`, `compile`,
`globals` and `getattr`, primitives with no mathematical use.

The most important negative result: **no mathematical name is missing from the
allowlist anywhere in the corpus.** Every name refused as "not offered" is an
external CAS interface, REPL plumbing, or a name the doctest invented.

## Executing it (`make doctest-execution`)

The validation sweep proves the server would *accept* Sage's mathematics; it
does not prove Sage computes it. `tests/test_sage_doctest_execution.py` closes
that, and it is the expensive half — 26 examples a second against 9,000, so the
whole corpus is about three and a half hours. It is therefore **opt-in and
sampled**, never on the pull-request path:

```bash
make doctest-execution                    # 60 docstrings, ~40s
BLOCKS=400 STRIDE=7 make doctest-execution   # a nightly's worth, ~7 minutes
```

Measured against SageMath 10.9: 400 docstrings, 2,163 examples, 1,279
comparable, **100% agreement, no mismatches and no unexpected errors**.

Comparison is SageMath's own `SageOutputChecker`, which implements the `...`
ellipsis and `# tol` semantics the corpus is written against; reimplementing it
would be inventing a second dialect of somebody else's format.

The denominator is the honest part. Of 2,163 examples, 869 are not compared —
they have no expected output, or their output is random, a memory address, a
warning, or Sage's column-aligned matrix layout. An example with nothing to
compare says nothing about whether Sage computed correctly, so counting it would
only flatter the number.

Five things a harness needs, each of which caused a false failure before it was
handled: expected exceptions (a `Traceback` block is an assertion), block
dependencies (exclusion means *do not compare*, never *do not execute*),
warnings, `# todo: not implemented` tags that mark a deliberately wrong answer,
and Sage's REPL matrix layout — which turned out to be a defect in this server
rather than a property of doctests, and was fixed: results now go through Sage's
own `format_list`, so those nine comparisons are made instead of skipped.

## What is not built yet

**Cython sources beyond docstring extraction.** `.pyx` docstrings are found by
their quotes rather than by parsing, which is coarser than the AST path used for
`.py`. It has been adequate — the `.pyx` files contribute ~98,000 examples and
their refusal profile matches the `.py` files — but a nested `"""` inside a
docstring would silently truncate a block.
