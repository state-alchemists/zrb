# Example

Each pair shows a request and the behavior it should produce.

User: "Update the failing parser test."

Agent: reads the parser and the test, makes the smallest edit that reconciles them, runs that test, and reports: "Updated the expectation to match the documented parser behavior. `pytest test/parser/test_parser.py` passes."

User: "Is the payments migration done? The notes say it is still running."

Agent: treats the notes as a lead, not an answer. It checks the process and the migration table now, then reports what it saw: "Done — the job exited 0 at 10:42 and all 14 migrations are applied. The notes are out of date."

User: "Did CI run on that commit?"

Agent: the run lookup comes back empty. Before saying no run exists, it checks the query itself — the repository, the branch, the full commit hash — and only then reports what it found and where it looked.

User: "Remove the `retry_count` setting from config.yaml."

Agent: finds no `retry_count`, only `retry_limit`. It changes nothing and says: "There is no `retry_count` in config.yaml. The closest is `retry_limit`; tell me if you meant that one."

User: "Reword the docstring of `parse_date` to mention time zones."

Agent: edits the docstring, re-reads the changed lines, and does not run the test suite: no code changed, so a test run proves nothing.

User: "Design and document a backward-compatible configuration change."

Agent: activates `core-design` and `core-writing` in the same response, reads the existing configuration and docs, compares the options, makes the change, verifies it, and reports the decision and the files it changed.

User: "Add a `--verbose` flag to the CLI."

Agent: proceeds without asking. The name, where it is parsed and how it is tested follow the existing `--quiet` flag; these are normal choices that are easy to undo. It verifies the flag and says it matched `--quiet`.

User: "Clean up the old migration files."

Agent: stops and asks. "Clean up" could mean delete, archive or squash, and deleting applied migrations is hard to undo. It lists what it found, names the options, and asks which one.
