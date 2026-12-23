"""Messaging between separate zrb chat sessions on one machine (ADR-0091).

`store` owns the shared folder (presence records and per-conversation inboxes)
and `inbox_watcher` is the receiving chat's reader. The main agent's tools,
`ListSessions` and `SendMessageToSession`, are `capabilities/tool/session_message.py`;
this package sits outside `tool/` because the terminal UI starts the watcher, and
`presentation/ui` must not import the tool package that imports it back.
"""
