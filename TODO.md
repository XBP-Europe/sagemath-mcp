# TODO

The live queue: open work only. Shipped changes are in
[CHANGELOG.md](CHANGELOG.md), security work is written up with its reproduction
and regression test in [REVIEW_ACTIONS.md](REVIEW_ACTIONS.md), and items are
removed from here once they ship or are decided against.

- [ ] **Raise the pillow floor once Pillow fixes CVE-2026-137940**, and drop
      it from `AUDIT_FLOORS_IGNORED` in the Makefile (the floor audit ignores
      it meanwhile; see the note above the floor in
      `sage-security-floors.txt`). No release fixed it on 2026-12-22; Pillow
      releases quarterly, so re-check from 2027-01-05.
- [ ] **Clear the `sagemath-*` PyPI namespace question** with sage-devel. Sage
      upstream owns `sagemath-standard`/`sagemath-symbolics`/… and this is a
      third-party package in that namespace. A friendly ask today, a forced
      rename after adoption.

- [ ] **Reach the actual audience**: announce on sage-devel and the Sage Zulip;
      talk to CoCalc (hosted Sage). Lead with the doctest-corpus acceptance
      figure — the strongest single credibility claim.

- [ ] **SageMath 11.0 migration.** 11.0.rc0 was trialled on 2026-12-07,
      11.0.rc1 on 2026-12-16 and 11.0.rc2 on 2026-12-22. Neither later
      candidate changed anything below: the same Python, the same denylist,
      allowlist and star-export differences, and the same three expected
      artifact-drift test failures (rc2: 2,175 passed; with main's artifacts
      its corpus read 98.8649% of 440,856). Re-run on the final image when it
      ships. On top of the 10.10 recipe (Dockerfile
      `FROM`, setup scripts, badge, MONOLITHIC figures):
      - Python moves to 3.14.4 (10.10 has 3.12.3). The allowlist gains `fma`
        (from `math`, for the pure-Python worker) and the builtin
        `PythonFinalizationError`, both harmless. `_IncompleteInputError` is
        no longer offered to caller code (item 110), so it needs nothing.
      - Denylist +1: `get_include_dirs`, new in `sage.misc.cython`. Correct.
      - Allowlist +25, all Sage mathematics: Ed25519 (`sage.crypto.ed25519`:
        `ed25519_sign`, `ed25519_verify`, ... and the `ED25519_*` integers),
        `TwistedEdwardsCurve` and `TwistedEdwardsPoint` (`ell_edwards`),
        `root_sum` (`sage.symbolic.rootsum`), and the two above.
      - Star exports: `modular_decomposition` gains `graph_from_quotient`,
        `modular_width` and `quotient_graph`;
        `sage.structure.set_factories_example` gains `TYPE_CHECKING` and
        `annotations`, typing plumbing that the generator could filter out.
      - Corpus with regenerated artifacts: 98.8835% of 441,112 examples
        accepted (379,419 accepted, 4,284 refused). With 10.10's artifacts it
        was 98.8671%. The rule shape is unchanged.

- [ ] **Reduce Gemini's intermittent client errors** and compare guidance
      changes using the repeated-run method in [TESTING.md](TESTING.md). A
      single run is not evidence that a change reliably reduces retries; the
      [2026-11-23 comparison](docs/gemini_client_comparison_2026-11-23.md)
      records the earlier small-sample baseline; the
      [PARI guidance comparison](docs/gemini_pari_guidance_comparison_2026-11-23.md)
      records a follow-up.

- [ ] **Directory listings that need the maintainer's accounts** (see
      [DISTRIBUTION.md](DISTRIBUTION.md#directories-and-plugin-catalogs)):
      request Verified status for the organization in the developer portal
      (claude.ai/directory/manage: Help and appeals, then Request verified; it
      needs a proven domain), because the Claude directory refuses a local MCP
      server from an unverified organization; then connect GitHub in that
      organization and submit the Claude Code plugin; claim the MCP Market and
      LobeHub listings; optionally claim the HOL listing.

- [ ] **The JOSS paper.** The skeleton is `paper/paper.md`, built to PDF by
      `.github/workflows/paper.yml`. The Zenodo concept DOI now exists
      (10.5281/zenodo.22939422, recorded 2026-09-24), so what still blocks it
      is evidence of research use by others (JOSS requires it; our own
      benchmarks are supporting material only), and the author's ORCID and
      sign-off on the AI usage disclosure.
