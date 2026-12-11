"""The memory tools: one search, two verbs.

There is no `log`, `diary`, `handover`, `pin` or `supersede` tool. A fact, a loop,
a diary entry and a handover are one call with different fields, so there is one
validation path, one refusal vocabulary and one commit rule.

Writing is the *only* way a memory changes, and every write is a merge: an
argument left out keeps its stored value. A reviewer restating a claim therefore
cannot silently drop the pin, and a session appending a diary paragraph cannot
wipe the handover left by the session before it. `body_mode='a'` adds a paragraph
to the day it names instead of replacing the body, so a day can grow without the
caller reading it back and sending it again.

The package splits that job by path: `search.py` reads, `remember.py` dispatches a
write, `fact.py` and `diary.py` own the two write paths, `forget.py` retires, and
`common.py` holds the lock and the refusals both write paths share.
"""

from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.tool.memory.forget import forget
from zrb.llm.capabilities.tool.memory.remember import remember
from zrb.llm.capabilities.tool.memory.search import search_memory

search_memory.__name__ = "SearchMemory"
remember.__name__ = "Remember"
forget.__name__ = "Forget"
# Reading is one call; the two verbs change the store.
tag(search_memory, Capability.READ)
tag(remember, Capability.EDIT)
tag(forget, Capability.EDIT)

__all__ = ["forget", "remember", "search_memory"]
