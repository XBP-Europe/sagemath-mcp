# TODO

The live queue: open work only. Shipped changes are in
[CHANGELOG.md](CHANGELOG.md), security work is written up with its reproduction
and regression test in [REVIEW_ACTIONS.md](REVIEW_ACTIONS.md), and items are
removed from here once they ship or are decided against.

- [ ] **Add a pillow floor once Pillow fixes CVE-2026-137940** (ImageMath
      integer division can crash; caller code cannot reach it). The 11.0 base
      image ships 13.0.0, which met the old floor, so the line went; put
      `pillow>=<fixed version>` back in `sage-security-floors.txt` when the fix
      ships, and update the lock (Dependabot's alerts track it). No release
      fixed it on 2026-12-28; Pillow releases quarterly, so re-check from
      2027-01-05.
- [ ] **docutils 0.23.1 for the `[passagemath]` extra** (GHSA-c3cf-rq9c-2hg9,
      high, and GHSA-v94f-35v7-v735; Dependabot alerts 116-119). The lock and
      the passagemath export hold 0.21.2: passagemath requires `sphinx<9`,
      Sphinx 8 allows docutils <0.22, and only Sphinx 9.2 takes 0.23 (on
      Python 3.13+). Nothing here runs a docutils writer and caller code cannot
      name it. Move when passagemath lifts the cap; the monolithic image has
      its floor already.
- [ ] **Clear the `sagemath-*` PyPI namespace question** with sage-devel. Sage
      upstream owns `sagemath-standard`/`sagemath-symbolics`/… and this is a
      third-party package in that namespace. A friendly ask today, a forced
      rename after adoption.

- [ ] **Reach the actual audience**: announce on sage-devel and the Sage Zulip;
      talk to CoCalc (hosted Sage). Lead with the doctest-corpus acceptance
      figure — the strongest single credibility claim.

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
