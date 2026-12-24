import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from zrb.llm.capabilities.skill.manager import Skill, SkillManager
from zrb.llm.capabilities.skill.manager import skill_manager as skill_manager_singleton


@pytest.fixture
def temp_skill_env(tmp_path):

    global_dir = tmp_path / "home" / ".claude" / "skills"
    global_dir.mkdir(parents=True)
    global_skill_dir = global_dir / "global-skill"
    global_skill_dir.mkdir()
    global_skill_file = global_skill_dir / "SKILL.md"
    global_skill_file.write_text(
        """---
name: global-skill
description: A global skill
---
""",
        encoding="utf-8",
    )

    project_dir = tmp_path / "project"
    project_dir.mkdir()
    project_skill_dir = project_dir / ".claude" / "skills" / "project-skill"
    project_skill_dir.mkdir(parents=True)
    project_skill_file = project_skill_dir / "SKILL.md"
    project_skill_file.write_text(
        """---
name: project-skill
description: A project skill
---
""",
        encoding="utf-8",
    )

    fallback_skill_file = project_dir / "fallback-skill.skill.md"
    fallback_skill_file.write_text(
        """# Fallback Skill
Fallback content
""",
        encoding="utf-8",
    )

    with (
        patch.object(Path, "home", return_value=tmp_path / "home"),
        patch("zrb.llm.capabilities.skill.manager_search_dirs.CFG") as mock_cfg,
    ):
        mock_cfg.ROOT_GROUP_NAME = "zrb"
        mock_cfg.LLM_SEARCH_HOME_ENABLED = True
        mock_cfg.LLM_SEARCH_PROJECT_ENABLED = True
        mock_cfg.LLM_CONFIG_DIR_NAMES = [".claude", ".zrb"]
        mock_cfg.LLM_PLUGIN_DIRS = []
        mock_cfg.LLM_BASE_SEARCH_DIRS = []
        mock_cfg.LLM_EXTRA_SKILL_DIRS = []

        yield project_dir


@pytest.fixture
def skill_manager(tmp_path):
    return SkillManager(root_dir=str(tmp_path))


def _builtin_mock_cfg(mock_cfg, *, enable_builtin_skills, extra_skill_dirs=None):
    "Configure a mocked CFG that disables home/project search so only the"
    mock_cfg.ROOT_GROUP_NAME = "zrb"
    mock_cfg.LLM_SEARCH_HOME_ENABLED = False
    mock_cfg.LLM_SEARCH_PROJECT_ENABLED = False
    mock_cfg.LLM_CONFIG_DIR_NAMES = [".claude", ".zrb"]
    mock_cfg.LLM_PLUGIN_DIRS = []
    mock_cfg.LLM_BASE_SEARCH_DIRS = []
    mock_cfg.LLM_EXTRA_SKILL_DIRS = extra_skill_dirs or []
    mock_cfg.LLM_BUILTIN_SKILLS_ENABLED = enable_builtin_skills


@pytest.fixture
def manager(tmp_path):
    return SkillManager(root_dir=str(tmp_path))


def test_skill_manager_scan(temp_skill_env):
    manager = SkillManager(root_dir=str(temp_skill_env))
    skills = manager.scan()

    skill_names = [s.name for s in skills]
    assert "global-skill" in skill_names
    assert "project-skill" in skill_names
    assert "Fallback Skill" in skill_names

    global_skill = next(s for s in skills if s.name == "global-skill")
    assert global_skill.description == "A global skill"

    project_skill = next(s for s in skills if s.name == "project-skill")
    assert project_skill.description == "A project skill"

    fallback_skill = next(s for s in skills if s.name == "Fallback Skill")
    assert fallback_skill.description == "No description"


def test_skill_manager_precedence(temp_skill_env):

    override_dir = temp_skill_env / ".claude" / "skills" / "global-skill"
    override_dir.mkdir(parents=True, exist_ok=True)
    override_file = override_dir / "SKILL.md"
    override_file.write_text(
        """---
name: global-skill
description: Overridden description
---
Overridden content
""",
        encoding="utf-8",
    )

    manager = SkillManager(root_dir=str(temp_skill_env))
    skills = manager.scan()

    global_skill = next(s for s in skills if s.name == "global-skill")
    assert global_skill.description == "Overridden description"
    assert "Overridden content" in manager.get_skill_content("global-skill")


def test_skill_manager_reload(tmp_path):
    manager = SkillManager(root_dir=str(tmp_path))
    manager.scan()

    new_skill_file = tmp_path / "new.skill.md"
    new_skill_file.write_text("# New Skill")

    assert manager.get_skill("New Skill") is None

    manager.reload()
    assert manager.get_skill("New Skill") is not None


def test_skill_manager_add_skill(skill_manager):
    skill_manager.scan()
    skill = Skill(name="test-skill", path="test.md", description="test")
    skill_manager.add_skill(skill)
    assert skill_manager.get_skill("test-skill") == skill


def test_skill_manager_get_skill_partial_match(skill_manager):
    skill_manager.scan()
    skill = Skill(
        name="my-long-skill-name", path="/path/to/skill.md", description="test"
    )
    skill_manager.add_skill(skill)
    assert skill_manager.get_skill("my-long-skill-name") == skill
    assert skill_manager.get_skill("/path/to/skill.md") == skill
    assert skill_manager.get_skill("non-existent") is None


def test_skill_manager_get_skill_content_factory(skill_manager):
    skill_manager.scan()
    skill = Skill(
        name="factory-skill",
        path="factory.md",
        description="test",
        content_factory=lambda: "dynamic content",
    )
    skill_manager.add_skill(skill)
    assert skill_manager.get_skill_content("factory-skill") == "dynamic content"


def test_skill_manager_get_skill_content_string(skill_manager):
    skill_manager.scan()
    skill = Skill(
        name="string-skill",
        path="string.md",
        description="test",
        content="static content",
    )
    skill_manager.add_skill(skill)
    assert skill_manager.get_skill_content("string-skill") == "static content"


def test_skill_manager_get_skill_content_file(skill_manager, tmp_path):
    skill_manager.scan()
    skill_file = tmp_path / "file.md"
    skill_file.write_text("file content")
    skill = Skill(name="file-skill", path=str(skill_file), description="test")
    skill_manager.add_skill(skill)
    assert skill_manager.get_skill_content("file-skill") == "file content"


def test_skill_manager_get_skill_content_error(skill_manager):
    skill_manager.scan()
    skill = Skill(name="error-skill", path="/non/existent/path.md", description="test")
    skill_manager.add_skill(skill)
    assert "Error reading skill file" in skill_manager.get_skill_content("error-skill")


def test_skill_manager_scan_markdown_h1_fallback(skill_manager, tmp_path):
    skill_dir = tmp_path / "h1-skill"
    skill_dir.mkdir()
    skill_file = skill_dir / "SKILL.md"
    skill_file.write_text("# My H1 Skill\nSome description")

    skills = skill_manager.scan(search_dirs=[tmp_path])
    assert any(s.name == "My H1 Skill" for s in skills)


def test_skill_manager_scan_markdown_frontmatter(skill_manager, tmp_path):
    skill_dir = tmp_path / "fm-skill"
    skill_dir.mkdir()
    skill_file = skill_dir / "SKILL.md"
    skill_file.write_text("""---
name: Custom Name
description: Custom Description
argument-hint: "[arg]"
allowed-tools: Tool1, Tool2
model: gpt-4
context: fork
agent: Architect
---
""")

    skills = skill_manager.scan(search_dirs=[tmp_path])
    skill = skill_manager.get_skill("Custom Name")
    assert skill is not None
    assert skill.description == "Custom Description"
    assert skill.argument_hint == "[arg]"
    assert skill.allowed_tools == ["Tool1", "Tool2"]
    assert skill.model == "gpt-4"
    assert skill.context == "fork"
    assert skill.agent == "Architect"


def test_skill_manager_scan_markdown_allowed_tools_list(skill_manager, tmp_path):
    skill_file = tmp_path / "SKILL.md"
    skill_file.write_text("""---
name: list-tools
allowed-tools: [T1, T2]
---
""")
    skill_manager.scan(search_dirs=[tmp_path])
    skill = skill_manager.get_skill("list-tools")
    assert skill.allowed_tools == ["T1", "T2"]


def test_skill_manager_scan_python_variable(skill_manager, tmp_path):
    skill_file = tmp_path / "test.skill.py"
    skill_file.write_text("""
from zrb.llm.capabilities.skill.manager import Skill
skill = Skill(name="py-skill", path=__file__, description="py desc")
""")

    skills = skill_manager.scan(search_dirs=[tmp_path])
    assert any(s.name == "py-skill" for s in skills)


def test_rescanning_a_python_skill_does_not_pile_up_modules(skill_manager, tmp_path):
    (tmp_path / "again.skill.py").write_text("""
from zrb.llm.capabilities.skill.manager import Skill
skill = Skill(name="again", path=__file__, description="d")
""")

    def loaded_skill_modules():
        return {name for name in sys.modules if name.startswith("zrb_skill_")}

    skill_manager.scan(search_dirs=[tmp_path])
    after_first = loaded_skill_modules()
    for _ in range(3):
        skills = skill_manager.scan(search_dirs=[tmp_path])

    assert any(s.name == "again" for s in skills)
    assert loaded_skill_modules() == after_first


def test_skill_manager_scan_python_factory(skill_manager, tmp_path):
    skill_file = tmp_path / "factory.skill.py"
    skill_file.write_text("""
from zrb.llm.capabilities.skill.manager import Skill
def get_skill():
    return Skill(name="factory-py-skill", path=__file__, description="factory py desc")
""")

    skills = skill_manager.scan(search_dirs=[tmp_path])
    assert any(s.name == "factory-py-skill" for s in skills)


def test_skill_manager_scan_python_no_skill_obj(skill_manager, tmp_path):
    skill_file = tmp_path / "test.skill.py"
    skill_file.write_text("x = 1")
    skills = skill_manager.scan(search_dirs=[tmp_path])
    assert len(skills) == 0


def test_skill_manager_max_depth(tmp_path):
    project_dir = tmp_path / "project_depth"
    project_dir.mkdir()

    d1 = project_dir / "d1"
    d1.mkdir()
    (d1 / "SKILL.md").write_text("# Skill 1")

    curr = project_dir
    for i in range(1, 7):
        curr = curr / f"dir{i}"
        curr.mkdir()
    (curr / "SKILL.md").write_text("# Deep Skill")

    manager = SkillManager(root_dir=str(project_dir), max_depth=5)
    skills = manager.scan()
    skill_names = [s.name for s in skills]

    assert "Skill 1" in skill_names
    assert "Deep Skill" not in skill_names

    manager = SkillManager(root_dir=str(project_dir), max_depth=10)
    skills = manager.scan()
    skill_names = [s.name for s in skills]
    assert "Deep Skill" in skill_names


def test_skill_manager_ignore_dirs(skill_manager, tmp_path):
    ignore_dir = tmp_path / "node_modules"
    ignore_dir.mkdir()
    skill_file = ignore_dir / "SKILL.md"
    skill_file.write_text("# Ignored Skill")

    skills = skill_manager.scan(search_dirs=[tmp_path])
    assert not any(s.name == "Ignored Skill" for s in skills)


def test_skill_manager_get_search_directories_project_hierarchy(tmp_path):

    root = tmp_path / "root"
    mid = root / "mid"
    leaf = mid / "leaf"
    leaf.mkdir(parents=True)

    (root / ".zrb" / "skills").mkdir(parents=True)
    (mid / ".claude" / "skills").mkdir(parents=True)
    (leaf / ".zrb" / "skills").mkdir(parents=True)

    manager = SkillManager(root_dir=str(leaf))
    with patch("zrb.llm.capabilities.skill.manager_search_dirs.CFG") as mock_cfg:
        mock_cfg.ROOT_GROUP_NAME = "zrb"
        mock_cfg.LLM_SEARCH_HOME_ENABLED = True
        mock_cfg.LLM_SEARCH_PROJECT_ENABLED = True
        mock_cfg.LLM_CONFIG_DIR_NAMES = [".claude", ".zrb"]
        dirs = [str(d) for d in manager.search_dirs]
        assert any(os.path.join("root", ".zrb", "skills") in d for d in dirs)
        assert any(os.path.join("mid", ".claude", "skills") in d for d in dirs)
        assert any(os.path.join("leaf", ".zrb", "skills") in d for d in dirs)


def test_skill_manager_get_search_directories_plugins(skill_manager, tmp_path):

    skill_dir = tmp_path / "my_skills"
    (skill_dir / "test-skill").mkdir(parents=True)
    (skill_dir / "test-skill" / "SKILL.md").write_text("# Test Skill")

    with patch("zrb.llm.capabilities.skill.manager_search_dirs.CFG") as mock_cfg:
        mock_cfg.ROOT_GROUP_NAME = "zrb"
        mock_cfg.LLM_SEARCH_HOME_ENABLED = True
        mock_cfg.LLM_SEARCH_PROJECT_ENABLED = True
        mock_cfg.LLM_CONFIG_DIR_NAMES = [".claude", ".zrb"]
        mock_cfg.LLM_EXTRA_SKILL_DIRS = [str(skill_dir)]
        dirs = skill_manager.search_dirs
        assert any(str(skill_dir) == str(d) for d in dirs)


def test_skill_manager_get_search_directories_with_plugins(skill_manager, tmp_path):

    plugin_root = tmp_path / "plugins"
    plugin_dir = plugin_root / "my-plugin"
    (plugin_dir / ".claude-plugin").mkdir(parents=True)
    (plugin_dir / ".claude-plugin" / "plugin.json").write_text('{"name": "my-plugin"}')
    (plugin_dir / "skills" / "plugin-skill").mkdir(parents=True)
    (plugin_dir / "skills" / "plugin-skill" / "SKILL.md").write_text("# Plugin Skill")

    with patch("zrb.llm.capabilities.skill.manager_search_dirs.CFG") as mock_cfg:
        mock_cfg.ROOT_GROUP_NAME = "zrb"
        mock_cfg.LLM_SEARCH_HOME_ENABLED = True
        mock_cfg.LLM_SEARCH_PROJECT_ENABLED = True
        mock_cfg.LLM_CONFIG_DIR_NAMES = [".claude", ".zrb"]
        mock_cfg.LLM_PLUGIN_DIRS = [str(plugin_root)]
        dirs = skill_manager.search_dirs

        assert any(os.path.join("my-plugin", "skills") in str(d) for d in dirs)


def test_skill_manager_scan_permission_error(skill_manager, tmp_path):
    with patch("pathlib.Path.iterdir", side_effect=PermissionError):
        skills = skill_manager.scan(search_dirs=[tmp_path])
        assert len(skills) == 0


def test_builtin_core_skills_dir_always_in_search_dirs(tmp_path):
    "core_skills/ is searched even when builtin utility skills are disabled."
    manager = SkillManager(root_dir=str(tmp_path))
    with patch("zrb.llm.capabilities.skill.manager_search_dirs.CFG") as mock_cfg:
        _builtin_mock_cfg(mock_cfg, enable_builtin_skills=False)
        dirs = [str(d).replace("\\", "/") for d in manager.search_dirs]
    assert any(d.endswith("llm_plugin/core_skills") for d in dirs)
    assert not any(d.endswith("llm_plugin/skills") for d in dirs)


def test_builtin_skills_dir_present_when_enabled(tmp_path):
    manager = SkillManager(root_dir=str(tmp_path))
    with patch("zrb.llm.capabilities.skill.manager_search_dirs.CFG") as mock_cfg:
        _builtin_mock_cfg(mock_cfg, enable_builtin_skills=True)
        dirs = [str(d).replace("\\", "/") for d in manager.search_dirs]
    assert any(d.endswith("llm_plugin/core_skills") for d in dirs)
    assert any(d.endswith("llm_plugin/skills") for d in dirs)


def test_builtin_skills_toggle_off_keeps_core_drops_utility(tmp_path):
    "Disabling builtin skills suppresses utility skills but never core skills,"
    extra = tmp_path / "extra_skills"
    (extra / "my-extra").mkdir(parents=True)
    (extra / "my-extra" / "SKILL.md").write_text(
        "---\nname: my-extra\ndescription: custom\n---\n# Extra\n",
        encoding="utf-8",
    )
    manager = SkillManager(root_dir=str(tmp_path))
    with patch("zrb.llm.capabilities.skill.manager_search_dirs.CFG") as mock_cfg:
        _builtin_mock_cfg(
            mock_cfg, enable_builtin_skills=False, extra_skill_dirs=[str(extra)]
        )
        names = [s.name for s in manager.scan()]
    assert "core-coding" in names
    assert "init" not in names
    assert "my-extra" in names


def test_builtin_skills_toggle_on_loads_core_and_utility(tmp_path):
    manager = SkillManager(root_dir=str(tmp_path))
    with patch("zrb.llm.capabilities.skill.manager_search_dirs.CFG") as mock_cfg:
        _builtin_mock_cfg(mock_cfg, enable_builtin_skills=True)
        names = [s.name for s in manager.scan()]
    assert "core-coding" in names
    assert "init" in names


def test_skill_defaults():
    skill = Skill(name="s", path="p", description="d")
    assert skill.name == "s"
    assert skill.path == "p"
    assert skill.description == "d"
    assert skill.model_invocable is True
    assert skill.user_invocable is True
    assert skill.argument_hint is None
    assert skill.allowed_tools == []
    assert skill.model is None
    assert skill.context is None
    assert skill.agent is None
    assert skill.content is None
    assert skill.content_factory is None
    assert skill.companion_files == []


def test_project_skill_overrides_builtin_skill_of_same_name(temp_skill_env):
    skill_dir = temp_skill_env / ".claude" / "skills" / "core-coding"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: core-coding\ndescription: Project coding\n---\nProject body\n",
        encoding="utf-8",
    )

    manager = SkillManager(root_dir=str(temp_skill_env))
    manager.scan()

    skill = manager.get_skill("core-coding")
    assert skill is not None
    assert skill.description == "Project coding"
    assert "Project body" in manager.get_skill_content("core-coding")
