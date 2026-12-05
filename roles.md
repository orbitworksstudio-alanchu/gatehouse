# Roles

## Application roles

An organization member is an `owner` or `staff`. Every other user is an attendee for that organization. Roles apply per organization.

| Action | Owner | Staff | Attendee |
| --- | --- | --- | --- |
| View the organization, members, drafts and event orders | Yes | Yes | Private resource |
| Create, edit and publish events and ticket types | Yes | Yes | Private resource |
| Check in, view attendees, import and export CSV, upload covers | Yes | Yes | Private resource |
| Cancel events, issue refunds, view the ledger, manage members or webhooks | Yes | Forbidden | Private resource |
| View published events, buy tickets and join waitlists | Yes | Yes | Yes |
| View own orders | Yes | Yes | Yes |
| Pay or cancel own orders | Yes | Yes | Yes |
| Pay or cancel another buyer's order for an event in the organization | Forbidden | Forbidden | Private resource |

For an authenticated caller, private resources outside their visibility return `404 not_found`. A visible resource with a disallowed action returns `403 forbidden`. [Engineering decisions](DECISIONS.md#d06--tenant-access-and-membership-writes) describe the shared guards for downstream handlers.

PostgreSQL has a bootstrap administrator and an application role restricted to the Gatehouse database and application schema for normal operation.

## Development responsibilities

| Role | Responsibility |
| --- | --- |
| Founder | Controls assignment scope, competition interpretations, acceptance and publication |
| Assigned writer (Codex for A01–A04 and A06, Claude Code for A05) | Implements the authorized assignment, verifies the candidate and preserves evidence |
| Independent reviewer, when assigned | Reviews a pinned candidate and its evidence within the granted scope |
