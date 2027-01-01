🔖 [Documentation Home](../README.md) > [Agent](README.md) > Session Messaging

# Session Messaging

Let two `zrb llm chat` terminals on one machine hand work to each other. One might be building while the other writes docs. The agent in one lists the other sessions and sends a message; the other receives it as a peer's words, never the user's.

It is on by default and needs no setup: open both chats and ask one to "tell the docs session the API changed".

## Table of Contents

- [What the agent gets](#what-the-agent-gets)
- [How a message arrives](#how-a-message-arrives)
- [Limits](#limits)
- [Renaming with /save](#renaming-with-save)
- [Settings](#settings)
- [Related](#related)

## What the agent gets

| Tool | Does |
| --- | --- |
| `ListSessions` | Lists every other session on this machine: its name, live or offline, working directory, last activity and unread count |
| `SendMessageToSession(session, message)` | Leaves a message for the named session. Refuses this session, an empty message and an unknown name (it lists the known ones) |

- Both are for the main agent only.
- Both run without asking. They write only into the shared folder, and what the receiver does with a message is decided on its side.
- A reply comes back as a message to the sender, not as the tool's result.

## How a message arrives

| The receiver is… | The message is read… |
| --- | --- |
| In the middle of a turn | At its next model request |
| Idle | Within about a second, as a turn of its own |
| Not running | When that conversation is next opened (`/load`, `--session`) |

- The message starts with a header naming the sending session and its working directory, and says it is a peer, not the user.
- It grants no permission. Every tool the receiver then calls goes through the receiver's own [approval rules](permissions.md).
- Files the user staged with `/attach` wait for the user's own next message.
- **Only the terminal chat receives.** A session run by the [web runner](../operations/web-ui.md) can send, but has no presence record and reads no inbox.

## Limits

Two sessions cannot talk forever. After `ZRB_LLM_SESSION_MESSAGE_MAX_CONSECUTIVE` messages in a row (default `5`) with nothing typed by the user, the receiving chat stops taking messages and says how many wait. They are read once the user writes. `0` removes the limit.

## Renaming with /save

`/save <name>` moves the chat to a copy under the new name. Messages that wait under the old name, and any a peer sends to it later, follow the chat to the new name.

If another chat still has the old conversation open, nothing moves and that chat keeps its own inbox. Opening the old conversation again removes the forward.

## Settings

| Variable | Default | Effect |
| --- | --- | --- |
| `ZRB_LLM_SESSION_MESSAGE_ENABLED` | `on` | `off` removes the two tools and stops reading the inbox; messages already sent wait |
| `ZRB_LLM_SESSION_MESSAGE_POLL_INTERVAL` | `2000` | How often (ms) a terminal chat reads its inbox and refreshes its presence. Clamped to `500`-`10000`, since a longer wait would show a running chat offline; `5000` under `ZRB_LLM_UI_LOW_POWER_ENABLED`. Not run while the feature is `off`; turning it back on takes effect at the next start of the chat |
| `ZRB_LLM_SESSION_MESSAGE_MAX_CONSECUTIVE` | `5` | The cap under [Limits](#limits) |
| `ZRB_LLM_SESSION_MESSAGE_DIR` | `~/.zrb/llm-session-message/` | The shared folder. Sessions reach each other only if they share it |

Full descriptions are in [Timeouts & Limits](../configuration/llm-limits.md) and [Conversation Context](../configuration/llm-context.md). The design is [ADR-0183](../adr/adr-0183.md).

## Related

- [Chat](chat.md): the terminal chat and its commands (`/save`, `/load`, `/attach`)
- [Sub-agents](sub-agents.md): delegation inside one session, as opposed to messages between sessions
- [Permissions](permissions.md): the receiver runs a peer's message under its own approvals
- [Tools](tools.md): `ListSessions` and `SendMessageToSession` among the built-in tools
- [LLM Limits](../configuration/llm-limits.md): the settings reference
- [Context and memory](context-and-memory.md): how long chats stay in budget and what the agent remembers

---

🔖 [Documentation Home](../README.md) > [Agent](README.md) > Session Messaging
