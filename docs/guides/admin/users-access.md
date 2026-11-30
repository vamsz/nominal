# Users, roles and access

Who can see and do what. Access is denied by default and granted by three things together: a role, program
membership, and, for anyone outside the program, an explicit share.

**For:** Org Admins and Program Leads.

## Identity

REDline has no passwords of its own. Users sign in through **Keycloak** (OpenID Connect), which provides single
sign-on, multi-factor authentication, and LDAP / Active Directory federation. The API validates the signed token on
every request.

- An **org** is a Keycloak group `/orgs/<slug>`. Every query is scoped to the caller's org.
- A **role** is a Keycloak realm role.

Connect your directory and enforce MFA in the Keycloak admin console (`/admin` on port 8080 of the server).

## Roles

| Role | Can |
|---|---|
| Org Admin | Everything in the org: users, all programs, audit log and export, system status, AI provider |
| Program Lead | Create programs; in their programs: plan (requirements, test plans, limits), manage members, share, reopen closed test points, plus everything a Test Engineer can do |
| Test Engineer | In their programs: import and re-parse, start live feeds, run procedures, close test points, raise findings, create formulas and workbooks |
| Analyst | In their programs: view, analyze, comment, export |
| External Viewer | Only datasets explicitly shared with them through the Share Portal; never programs, assets or fleet data |

Roles apply **inside programs the user is a member of**. An Org Admin sees every program in the org.

## Add users

**People → invite** (Org Admin): email, name and role. REDline creates the Keycloak user in your org with a temporary
password the user changes at first sign-in. With a directory connected, users appear on first sign-in instead.

## Program membership

**Programs → (program) → Members → Add member** (Program Lead or Org Admin). Choose the user and their role in this
program. Remove members the same way. Membership changes are audited.

## External parties

Never add government or vendor staff as program members. Give them an **External Viewer** account in their own org
and share specific runs with them through the [Share Portal](../collaboration/share-portal.md): scoped, expiring,
revocable, watermarked, audited.

## Machine access

Rigs, CI pipelines and scripts use **program API keys** (Programs → (program) → **Connections** → **Create key**).
A key acts within one program, can be revoked, and its last use is recorded. Edge devices use their own signed
identity: see [Edge agent](../live/edge-agent.md).
