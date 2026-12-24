"""Reading a markdown skill's YAML frontmatter into `Skill` fields."""

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.manager import hook_manager
from zrb.llm.capabilities.hook.skill_frontmatter import apply_skill_frontmatter_hooks
from zrb.util.frontmatter import parse_frontmatter


def parse_skill_frontmatter(content: str, full_path: str) -> dict:
    """The `Skill` fields a markdown skill's YAML frontmatter declares.

    Malformed frontmatter yields defaults rather than dropping the skill; `name`
    is present only when the frontmatter set it.
    """
    fields: dict = {
        "description": "No description",
        "model_invocable": True,
        "user_invocable": True,
        "argument_hint": None,
        "allowed_tools": [],
        "model": None,
        "context": None,
        "agent": None,
        "preload": [],
    }
    # A leading BOM is metadata, not content: tolerate it here too, so a caller
    # that read the file as plain UTF-8 still gets its frontmatter.
    content = content.removeprefix("\ufeff")
    if not content.startswith("---"):
        return fields
    try:
        frontmatter, _ = parse_frontmatter(content)
    except Exception:
        CFG.LOGGER.warning(
            f"Failed to parse YAML frontmatter in {full_path}", exc_info=True
        )
        return fields
    try:
        _fill_fields(fields, frontmatter)
        apply_skill_frontmatter_hooks(hook_manager, frontmatter.get("hooks"), full_path)
    except Exception:
        CFG.LOGGER.warning(
            f"Failed to parse YAML frontmatter in {full_path}", exc_info=True
        )
    return fields


def _fill_fields(fields: dict, frontmatter: dict) -> None:
    if "name" in frontmatter:
        fields["name"] = frontmatter["name"]
    fields["description"] = frontmatter.get("description", fields["description"])
    fields["model_invocable"] = not frontmatter.get("disable-model-invocation", False)
    fields["user_invocable"] = frontmatter.get("user-invocable", True)
    fields["argument_hint"] = frontmatter.get("argument-hint")
    fields["allowed_tools"] = _parse_allowed_tools(frontmatter.get("allowed-tools"))
    fields["preload"] = _parse_name_list(frontmatter.get("preload"))
    for key in ("model", "context", "agent"):
        fields[key] = frontmatter.get(key)


def _parse_allowed_tools(raw: "str | list[str] | None") -> list[str]:
    """`allowed-tools` as a list, from either a comma-separated string or a list."""
    if isinstance(raw, str):
        return [tool.strip() for tool in raw.split(",")]
    if isinstance(raw, list):
        return raw
    return []


def _parse_name_list(raw: "str | list[str] | None") -> list[str]:
    """`preload` as a list of skill names, from a comma-separated string or a list."""
    if isinstance(raw, str):
        return [name.strip() for name in raw.split(",") if name.strip()]
    if isinstance(raw, list):
        return [str(name).strip() for name in raw if str(name).strip()]
    return []
