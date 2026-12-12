# Split

Use this when the planned change will not fit the repo's line limit
(`max_changed_lines`), or when the PR gate refuses the change for size. Do not
open an oversized PR and do not ask Alex: create Sub-tickets, and Familiar works
through them.

1. Cut the Ticket into slices that each fit the limit alone and can pass checks.
2. Call `create_sub_ticket(title, description)` once per slice. The server sets
   the parent, `ready-for-agent`, the repo label, the project and the delegate;
   you write only the title and the description.
3. Then call `finish`. Do not do the slices here and do not open a PR.

Write the description so a fresh run can start without this conversation:

- **What**: the one change this slice makes.
- **Acceptance**: the observable result and the checks that must pass.
- **Files**: the files you expect to touch.
- **Order**: what must land before it, or "independent".
- **Out of scope**: the parts that belong to later slices or to Alex.

Limits the server enforces: at most 5 Sub-tickets per Ticket, one level deep. A
Sub-ticket cannot be split again; finish its slice or record an assumption.
