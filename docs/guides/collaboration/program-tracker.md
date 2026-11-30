# Program Tracker

A program dashboard computed from the program's own data: campaign progress, requirement coverage, milestones and
risks. Progress is never typed in, so it cannot drift from reality.

**For:** Program Leads and program management.

## What it shows

**Programs → (program) → Tracker.**

| Panel | Computed from |
|---|---|
| Test points planned / flown / closed | Test plans; *flown* means a run was checked against the point; *closed* means signed off |
| Requirement coverage | The [verification matrix](../test/verification.md): verified, failed, in progress, not covered |
| Open findings | Findings not yet resolved, by severity |
| Test activity | Runs per week |
| Milestones | Due dates, status, and gating test plans |
| Risks | Likelihood × impact matrix with owners and mitigations |

## Milestones

**Add milestone** with a name, due date and note. Gate it on a test plan and it **completes itself** when every test
point in that plan closes. A gated milestone is the honest answer to "is the qualification campaign done?": it is
done when the evidence says so.

## Risks

**Add risk** with a title, likelihood (1–5), impact (1–5), owner and mitigation. Risks are placed on the
likelihood × impact grid; update them as mitigations land.

## Using it in reviews

Open the tracker in program reviews instead of slides. Every number links back to the test points, findings and runs
behind it, and every closed point links to its signed run and raw file checksum.
