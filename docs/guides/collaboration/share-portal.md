# Share Portal

Share a run with a government reviewer or a vendor outside your program: only the channels and time window you
choose, for a limited time, revocable, watermarked, and with every access recorded.

**For:** Program Leads (create shares) and external viewers (receive them).

## Share a run

1. Open the run and choose **Share**.
2. Choose the grantee: **one user by email**, or **a whole organization** by its identifier (for example `govt-lab`).
   Exactly one of the two.
3. Tick the **channels** to share. Nothing is ticked by default: only what you tick leaves the program.
4. Optionally limit the **time window** (start and end, seconds from run start).
5. Set the **expiry** (1 to 365 days, default 30) and add a note.

The share is recorded in your audit log with the grantee, channels, window and expiry.

## What the grantee sees

The grantee signs in with their own account and opens **Shared with me**. They see only what the grant allows:

- plots of the granted channels, inside the granted window,
- a CSV export of full-resolution samples within the grant.

Every export starts with a watermark line naming the person, their organization and the grant:

```
# CONTROLLED DATA · Shared to reviewer@govt-lab.example (govt-lab) · grant 3f2a9c1e · exported 2026-12-01T09:14:03Z
```

External viewers never see the program, its other runs, or org-wide data such as assets and the fleet.

## Monitor and revoke

**Programs → (program) → Shares** lists every grant with its status: active, expired or revoked. Open one to see
its **access log**: who viewed or exported, when, and from which IP address. These entries are written to *your*
audit log, so the data owner keeps the record.

**Revoke** ends access immediately. Exports already downloaded carry the watermark that names the recipient.

## Good practice

- Share the narrowest set of channels and the shortest window that answer the reviewer's question.
- Prefer sharing to a named person over a whole organization.
- Use short expiries for review cycles and renew if needed; renewal is a new, auditable grant.
