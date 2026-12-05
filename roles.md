# Roles

## Application roles

Gatehouse has two independent role layers in each organization:

- **Organization role:** `owner` or `staff` (membership). Any other user is a nonmember, which means an attendee or buyer for that organization.
- **Team role (Addendum A):** `lead` or `member` in one or more nested teams. Only organization members can join teams. Team roles narrow or extend staff access. They never change an owner's access.

A user **covers** an event when the event has no team or its team is in the subtree of any team they belong to. A user **leads** an event when its team is in the subtree of a team where they are lead. Nobody leads an unassigned event. Access never flows up or sideways.

| Action | Owner | Staff, no team | Team member (staff) | Team lead (staff) | Nonmember |
| --- | --- | --- | --- | --- | --- |
| View organization, members, teams and team members | Yes | Yes | Yes | Yes | 404 |
| See, edit and publish events, ticket types and their orders | All events | All events | Covered events | Covered events | 404 |
| Create, list or edit event promo codes | All events | All events | Covered events | Covered events | 404 |
| Check in, attendees, CSV import and export, cover upload | All events | All events | Covered events | Covered events | 404 |
| Create an event with `team_id` | Any team or none | Any team or none | Covered team or none | Covered team or none | 404 |
| Change an event's `team_id` | Yes | 403 | 403 | Only between teams they lead, never to none | 404 |
| Refund orders | All events | 403 | 403 | Led events | 404 |
| View ledger and summary | All entries | 403 | 403 | Entries for led events | 404 |
| Create, list and delete webhooks and read delivery history | All webhooks; new ones receive every event | 403 | 403 | Own webhooks only (others 404); new ones receive only led events | 404 |
| Cancel events, manage organization members | Yes | 403 | 403 | 403 | 404 |
| Create root teams, rename, move or delete teams | Yes | 403 | 403 | 403 | 404 |
| Create child teams | Anywhere | 403 | 403 | Under led subtree | 404 |
| Add or remove team members and leads | Anywhere | 403 | 403 | Led subtree, users already in that subtree, never a first or last team | 404 |
| View published events and seat maps, buy tickets, join waitlists | Yes | Yes | Yes | Yes | Yes |
| View, pay or cancel own orders and see own tickets | Yes | Yes | Yes | Yes | Yes |
| View another buyer's order | Yes | Yes | Covered events (else 404) | Covered events (else 404) | 404 |
| Pay or cancel another buyer's order | 403 | 403 | 403 if covered, else 404 | 403 if covered, else 404 | 404 |

Ticket detail and transfer use current-holder email for every caller, including organization owners. Organization order and attendee views still use event scope. A buyer's order detail and personal order list show the current holder and hide the ticket code when someone else holds it.

A webhook's scope is fixed at creation: an owner's receives every subscribed event, a lead's receives only events its creator leads when each event fires. Former leads keep their webhooks but cannot manage them and receive nothing new until they lead again ([D18](DECISIONS.md#d18--webhook-engine-and-team-scoped-recipients-a08)).

Staff in no team keep organization-wide event access (rule 3). When an owner removes a staff member's last team membership, that access returns. Events a caller cannot see return `404 not_found` on every route that takes the event or something inside it, and lists filter them out before pagination. A visible resource with a disallowed action returns `403 forbidden`. [D06](DECISIONS.md#d06--tenant-access-and-membership-writes) and [D16](DECISIONS.md#d16--teams-and-hierarchical-authorization-a07-addendum-a) describe the shared guards.

PostgreSQL has a bootstrap administrator and an application role restricted to the Gatehouse database and application schema for normal operation.

## Development responsibilities

| Role | Responsibility |
| --- | --- |
| Founder | Controls assignment scope, competition interpretations, acceptance and publication |
| Codex writer | A01–A04, A06 and A13 implementation. A16 release integration, final correction, runtime acceptance and publication verification. |
| Claude Code writer | A05 finance, A07 teams, A08 webhooks, A10 performance verification, A11 functional review and A12.1 corrections. A10.1 preserved and committed the interrupted A09 changes. |
| Independent review | A12 assessed the pre-Addendum B candidate and reported findings addressed in A12.1. |
| Claude Code independent preparation | A14 and A14.1 prepared black-box acceptance and the financial oracle. A15 prepared architecture, judge documentation and release materials. The preparation packages stayed outside the application checkout. |
