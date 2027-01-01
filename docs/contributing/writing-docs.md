🔖 [Documentation Home](../README.md) > [Contributing](README.md) > Writing Docs

# Writing Docs

How a page in `docs/` is shaped, so any page reads like every other page and a reader finds what they came for without reading everything.

## Table of Contents

- [What the research says](#what-the-research-says)
- [One page, one topic, one kind](#one-page-one-topic-one-kind)
- [The page skeleton](#the-page-skeleton)
- [Bullets, tables or prose](#bullets-tables-or-prose)
- [Sentences](#sentences)
- [Links and backlinks](#links-and-backlinks)
- [Things a page never does](#things-a-page-never-does)
- [Line format](#line-format)
- [Where each kind of page lives](#where-each-kind-of-page-lives)
- [Related](#related)

## What the research says

These rules come from a small body of evidence, summarized here so the rules do not read as taste:

- **Readers scan first.** In eye-tracking studies most readers scan a page before they read it. They fixate on headings until one matches their question, then read that section (the "layer-cake" pattern). Headings carry the page. ([NN/g: How users read on the web](https://www.nngroup.com/articles/how-users-read-on-the-web/), [NN/g: Text scanning patterns](https://www.nngroup.com/articles/text-scanning-patterns-eyetracking/))
- **Concise, scannable text tests better.** In the same studies, text cut to half its length and laid out for scanning, with meaningful subheadings, bullets and one idea per paragraph, measured much better on usability than the original.
- **Bullets only help when items are short.** A list of short parallel items is fast to scan. Long reasoning chopped into bullets loses its "because" and "so", and readers leave. ([NN/g: Formatting long-form content](https://www.nngroup.com/articles/formatting-long-form-content/))
- **Mixing kinds of docs hurts each kind.** A tutorial padded with explanation stops teaching, and a reference page padded with a tutorial stops being quick to look things up. Diátaxis names four kinds by what the reader needs: tutorial (learn by doing), how-to (reach a goal), reference (look up a fact), explanation (understand why). ([Diátaxis](https://diataxis.fr/))

## One page, one topic, one kind

- **One topic per page.** A topic is what a reader would search for: "inputs", "hooks", "sandbox". If two pages answer the same question, merge them. If one page answers two unrelated questions, split it.
- **One kind per page.** Decide whether the page teaches (tutorial), solves (how-to / guide), lists (reference) or explains (architecture, ADR). A guide may link to its reference, but it does not contain it.
- **Every fact has one home.** Other pages link to it rather than restate it. A setting is documented in `docs/configuration/`; a guide names the setting and links there.

## The page skeleton

Every page uses the same frame, so a reader knows where things are before they start:

1. **Breadcrumb** on the first and last line: `🔖 [Documentation Home](../README.md) > Section > Page`.
2. **Title** (`#`), named for the topic, not for a clever phrase.
3. **One or two sentences** saying what the page covers and who it is for. A reader who stops here knows whether to stay.
4. **Table of contents** when the page has more than three sections.
5. **Sections** (`##`) whose headings each answer a question or name a task: "Add a tool", "How approval is decided". A reader scanning only headings should understand the page.
6. **Related** (`## Related`), the last section: the pages that sit next to this one, each with a few words saying why to go there. This is the backlink list; see below.

Architecture pages and ADRs have their own fixed shapes, described in [Architecture → Editing these pages](../architecture/README.md#editing-these-pages) and [ADR index → How to read an entry](../adr/README.md#how-to-read-an-entry).

## Bullets, tables or prose

Pick the form from the shape of the content, not from habit:

| The content is… | Use |
| --- | --- |
| Several short, parallel items (options, rules, steps, files) | A bulleted list |
| Steps that must happen in order | A numbered list |
| Items that share the same attributes (name, default, meaning) | A table |
| A chain of reasoning: because, therefore, unless | Prose, one idea per paragraph |
| What the reader types or runs | A fenced code block, with a comment line naming the file when it matters |
| A flow between parts | A Mermaid diagram, then a sentence saying what it shows |

- Keep a bullet to one or two sentences. If it needs a paragraph, it is prose, or it needs its own heading.
- Start each bullet with its key word in **bold** when the list is a set of named things, so the eye can run down the left edge.
- Use prose for the *why*. A design rationale in bullets reads as a list of claims with the reasoning cut out.
- Put the answer first. Lead each section with the rule or the result, then the detail.

## Sentences

- Write short sentences in plain words. Prefer "use" to "utilize", "start" to "initiate".
- Say "you" to the reader and use the active voice: "zrb loads the file", not "the file is loaded".
- Name things the way the code and the UI name them, in `code font` when the reader types them.
- Give one example before the general rule when the rule is abstract.

## Links and backlinks

- **Link the first mention** of another topic in a section, not every mention.
- **Link both ways.** When page A sends a reader to page B for a topic they share, B's `## Related` section links back to A. A reader who lands on B from a search can still find A.
- **Link text says where it goes**: "see [Inputs](../tasks/inputs.md)", never "click [here](../tasks/inputs.md)".
- **Link the owner, not a copy.** A setting links to its row in `docs/configuration/`, a decision to its ADR, a file to its path.

## Things a page never does

- **No line numbers.** Code moves every week. Name the file, the class or the function instead: `src/zrb/task/base/base_task.py`, `BaseTask`. A line number is wrong by the next commit.
- **No version chains in living pages.** A guide describes zrb as it is now. Say what changed in the changelog and the upgrading guide, not in the page ("since 4.12 …", "previously …").
- **No names of people.** A page describes the system. Evidence belongs; who produced it does not.
- **No duplicated reference tables.** One table per fact, linked from elsewhere.

## Line format

Prose is one line per paragraph, with no wrapping at a fixed column. Markdown renders both forms identically, so this costs nothing at read time, and it makes an edit visible: a one-word change is a one-line diff instead of a re-wrapped ten-line block.

- Write a paragraph, and a list item, as a single line; let the editor scroll.
- Leave anything whose layout carries meaning exactly as it is: fenced blocks (diagrams, code, tables drawn in characters), markdown tables, headings, blockquotes, frontmatter, and a line ending in two spaces, which is a hard break the author asked for.
- Review such a change with `git diff -w`, which shows text only.

Nothing enforces the line format; the guard is a review comment. Two places stay out of scope on purpose. `src/zrb/llm/contracts/shared/markdown/` is model-facing prompt text: its bytes are part of the cached prefix, so a reformat there changes behaviour. Skill bodies and their companions under `src/zrb/llm_plugin/` are the same kind of text.

## Where each kind of page lives

| Kind | Directory | Example |
| --- | --- | --- |
| Tutorial | `docs/get-started/` | [Your first pipeline](../get-started/first-pipeline.md) |
| Guide (how-to) | `docs/tasks/`, `docs/agent/`, `docs/operations/` | [Add a hook](../agent/hooks.md) |
| Reference | `docs/configuration/`, the `*-reference.md` pages | [Environment variables](../configuration/env-vars.md) |
| Explanation | `docs/architecture/`, `docs/technical-specs/`, `docs/adr/` | [The System](../architecture/0-system/system.md) |
| Contributor process | `docs/contributing/` | [Agent Workflow](agent-workflow.md) |

The [Documentation Home](../README.md) lists every page once, under the section that owns it.

## Related

- [Maintainer Guide](maintainer-guide.md) — setting up, testing and submitting a change, including the doc guards that run in the suite
- [Coding Conventions → Documentation does not lag](coding-conventions.md#documentation-does-not-lag) — the rule that a change ships its docs
- [Architecture → Editing these pages](../architecture/README.md#editing-these-pages) — the fixed shape of an architecture page
- [ADR index](../adr/README.md) — the fixed shape of a decision record

---

🔖 [Documentation Home](../README.md) > [Contributing](README.md) > Writing Docs
