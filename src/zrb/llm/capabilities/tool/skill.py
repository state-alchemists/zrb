"""The two skill tools: `ActivateSkill` and `SearchSkill`.

Activation returns a skill body with its preloaded dependencies ahead of it, and says
so when a preload does not resolve; the search filters the catalogue by name and
description. Each is built per call, so a supplied `SkillManager` reaches the model.
Finding skills on disk belongs to `skill.manager`.
"""

from typing import Annotated

from pydantic import Field

from zrb.config.config import CFG
from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.skill.activation import create_activation_block
from zrb.llm.capabilities.skill.manager import Skill, SkillManager
from zrb.llm.capabilities.skill.manager import skill_manager as default_skill_manager
from zrb.llm.capabilities.skill.preload import format_preload_problems, resolve_preload
from zrb.llm.capabilities.tool.purpose import Purpose
from zrb.llm.contracts.util.roster import cap_items, search_roster


def create_activate_skill_tool(skill_manager: SkillManager | None = None):
    if skill_manager is None:
        skill_manager = default_skill_manager

    async def activate_skill(
        skill: Annotated[
            str,
            Field(
                description=(
                    "An exact skill name, e.g. 'core-coding'. A name that does "
                    "not resolve comes back with the valid ones listed — do "
                    "not guess twice."
                )
            ),
        ],
        purpose: Purpose = "",
    ) -> str:
        found = skill_manager.get_skill(skill)
        if not found:
            return _skill_not_found_message(skill, skill_manager)
        if not found.model_invocable:
            return (
                f"Skill '{skill}' is not invocable by the model. "
                "[SYSTEM SUGGESTION]: it is a user-facing command, not an "
                "agent skill — carry out the work yourself. "
                + _available_skills_hint(skill_manager)
            )

        content = skill_manager.get_skill_content(skill)
        if not content:
            return _skill_not_found_message(skill, skill_manager)

        return _compose_activation(skill_manager, found, content)

    activate_skill.__name__ = "ActivateSkill"
    # No roster here: the prompt's skill catalogue already lists the names, and
    # a pointer to that section would dangle when it is toggled off. An unknown
    # name gets the valid ones in its error instead.
    activate_skill.__doc__ = (
        "Activates specialized expertise from a skill.\n\n"
        "Returns the skill's full content, its directory path, and a listing of any\n"
        "companion files (scripts, docs, data). Use Read/Glob on the directory to\n"
        "access companion files referenced in the skill content.\n\n"
        "Call it before your first other tool call of a turn, once for each skill in\n"
        "the prompt's list that covers the work — reading and reviewing count.\n"
        "For a skill the list does not show, call SearchSkill first, then this,\n"
        "before any other work."
    )
    return tag(activate_skill, Capability.META)


def create_search_skill_tool(skill_manager: SkillManager | None = None):
    if skill_manager is None:
        skill_manager = default_skill_manager

    async def search_skill(
        query: Annotated[
            str,
            Field(
                description=(
                    "Words to match against skill names and descriptions "
                    "(case-insensitive). Leave empty to list activatable "
                    "skills unfiltered; the listing caps at 30 matches — "
                    "narrow the query for the rest."
                )
            ),
        ] = "",
        purpose: Purpose = "",
    ) -> str:
        skills = [s for s in skill_manager.get_skills() if s.model_invocable]
        return search_roster(skills, query) or _no_skill_match_message(query)

    search_skill.__name__ = "SearchSkill"
    # No roster or cap value here: the docstring ships on every request.
    search_skill.__doc__ = (
        "Searches the skill catalogue by name or description.\n\n"
        "Use it when the prompt's skill list is truncated, or a skill you need "
        "is not listed."
    )
    return tag(search_skill, Capability.META)


def _compose_activation(skill_manager: SkillManager, found: Skill, content: str) -> str:
    preloaded, problems = resolve_preload(skill_manager, found)
    blocks = [
        create_activation_block(
            dependency,
            skill_manager.get_skill_content(dependency.name) or dependency.description,
            preloaded_by=found.name,
        )
        for dependency in preloaded
    ]
    blocks.append(create_activation_block(found, content, announce=True))
    if problems:
        blocks.append(format_preload_problems(problems))
    return "\n\n".join(blocks)


def _no_skill_match_message(query: str) -> str:
    """Text for an empty search result."""
    if query.strip():
        return (
            f"No skills match '{query.strip()}'. [SYSTEM SUGGESTION]: retry with "
            "broader terms — matching covers skill names and descriptions."
        )
    return "No activatable skills are registered."


def _available_skills_hint(skill_manager: SkillManager) -> str:
    """The valid `skill` values, capped by ``LLM_MAX_SKILLS_IN_CATALOG``."""
    names = sorted(s.name for s in skill_manager.get_skills() if s.model_invocable)
    if not names:
        return "No activatable skills are registered."
    shown, hidden = cap_items(names, CFG.LLM_MAX_SKILLS_IN_CATALOG)
    hint = ", ".join(shown)
    if hidden > 0:
        hint += f", and {hidden} more (use SearchSkill to list them)"
    return f"Activatable skills are: {hint}."


def _skill_not_found_message(skill: str, skill_manager: SkillManager) -> str:
    """Not-found error that lists the valid skills (mirrors ``agent_not_found_message``)."""
    return f"Skill '{skill}' not found. [SYSTEM SUGGESTION]: " + _available_skills_hint(
        skill_manager
    )
