🔖 [Documentation Home](../README.md) > Contributing

# Contributing to Zrb

The task index for working on zrb itself: start from the job you have, not the file. The rules live in [Coding Conventions](coding-conventions.md) and [Framework Conventions](framework-conventions.md); where code lives is in the [Code Map](code-map.md); a symptom-to-file lookup is the [Change Map](../architecture/change-map.md).

Adding behaviour to your own setup, without changing zrb? Start at [Extending zrb](../extending-zrb.md) instead.

## Table of Contents

- [I want to…](#i-want-to)
- [Before you open a PR](#before-you-open-a-pr)
- [Related](#related)

## I want to…

| I want to… | Read |
| --- | --- |
| Set up a dev environment, run the tests, and understand why a gate failed | [Maintainer Guide → Getting Started](maintainer-guide.md#getting-started) |
| Know which pattern zrb expects for the code I am adding | [Which pattern do I reach for?](which-pattern.md) |
| Know which rules a test will hold me to | [Framework Conventions (R1–R13)](framework-conventions.md) |
| Read the coding conventions in one place (style, naming, imports, tests, docs) | [Coding Conventions](coding-conventions.md) |
| Find the module that owns a behavior | [Code Map](code-map.md) |
| See every file of one feature across layers | [Feature Index](feature-index.md) (generated) |
| Hit an unfamiliar term | [Glossary](glossary.md) |
| Branch, open a PR, get the review and the checks green | [Agent Workflow](agent-workflow.md) |
| Write or restructure a docs page | [Writing Docs](writing-docs.md) |
| Write a changelog entry, compact a version line, or publish a release | [Releasing](releasing.md) |
| Measure imports or profile a command | [Performance](performance.md) |
| Judge the agent's results, or run a one-on-one session | [Evaluating the Agent](evaluating-the-agent.md) |
| Understand the goals and forces behind the codebase | [Architecture → Context](../architecture/README.md#context) |
| Understand how a subsystem is designed, part by part | [Architecture](../architecture/README.md) |
| Find out why something was decided, or record a new decision | [Architecture Decision Records](../adr/README.md) |
| Go deep on context propagation, memory or history sanitization | [Technical Specs](../technical-specs/README.md) |

## Before you open a PR

- Activate `.venv` and run `./zrb-test.sh` (`./zrb-test.sh ratchet` for a prose-only change).
- Update the docs and examples the change affects, in the same diff.
- Write or rewrite an ADR if you made a design decision.
- Leave the changelog entry and the version number alone: they are cut at release, from the merged pull requests.

See [Maintainer Guide → Submitting a Change](maintainer-guide.md#submitting-a-change) and [Agent Workflow](agent-workflow.md).

## Related

- [Architecture](../architecture/README.md): the design, for a maintainer who wants the why
- [Technical Specs](../technical-specs/README.md): exact internals behind the architecture pages
- [Extending zrb](../extending-zrb.md): the user-facing side, for someone who wants to extend without changing zrb
- [ADR index](../adr/README.md): the decision log

---

🔖 [Documentation Home](../README.md) > Contributing
