# Issue tracker — Local Markdown

Issues and specs live under `.scratch/`.

- Store each feature in `.scratch/<feature-slug>/` with its spec in `spec.md`.
- Store implementation tickets in `issues/<NN>-<slug>.md` within the feature directory. Use one file per ticket and number them from `01` in dependency order.
- Record the triage state in `Status:` near the top of each ticket. Use the strings in [Triage labels](triage-labels.md).
- During triage, record one category in `Category:` using `bug` or `enhancement`. A `wontfix` status closes a local ticket.
- Append comments and conversation history under `## Comments`.

When publishing, create the feature directory and the appropriate spec or ticket file as needed. When fetching, read the referenced file or resolve the ticket number within the relevant feature.

## Wayfinding

- Keep the map at `.scratch/<effort>/map.md` and its child tickets at `.scratch/<effort>/issues/<NN>-<slug>.md`.
- Put the question in the child ticket body. Use `Type:` for `research`, `prototype`, `grilling`, or `task`. Use `Status:` for `claimed` or `resolved`.
- List dependencies as `Blocked by: NN, NN`. A ticket is unblocked when all listed tickets are resolved.
- Pick the first open, unblocked, unclaimed ticket by number. Save `Status: claimed` before starting work.
- To resolve a ticket, append an `## Answer` section, set `Status: resolved`, and add a summary and link under `Decisions-so-far` in the map.
