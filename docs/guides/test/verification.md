# Requirements verification

The verification matrix answers the reviewer's question: for each requirement, is it demonstrated, and where is the
evidence?

**For:** Program Leads, quality, and government reviewers (through the Share Portal).

## The matrix

**Programs → (program) → Requirements** shows every requirement with the test points that verify it, each test
point's latest verdict, its closure sign-off, and the evidence: the run and the SHA-256 of its immutable raw file.

Each requirement has one status:

| Status | Meaning |
|---|---|
| verified | every linked test point is closed (closure itself requires a passing run) |
| failed | a linked open test point fails on its latest run |
| in progress | linked test points exist, not all closed, none failing |
| not covered | no test point verifies it yet |

This works for GSQR / QR parameter tracking: enter each parameter as a requirement with its category (essential or
desirable), the reference paragraph and the target value.

## Link requirements to test points

When you add a test point, choose the requirement it verifies. One requirement can be verified by several test
points; it becomes *verified* only when all of them are closed.

## Export

- **Export CSV**: the matrix as a spreadsheet, one row per requirement and test point.
- **Printable report**: an HTML report with status, sign-offs and evidence checksums, ready to print to PDF.

Both are generated from live data at the time of export. The checksums let a reviewer confirm, at any later date,
that the evidence file is the one that was signed off.
