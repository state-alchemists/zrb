"""A prompt file is rules to read, not prompt syntax.

`expand_prompt` runs over the composed system prompt with no byte budget and no
project boundary, and prompt overrides are found by walking the project's
directories up to home. So a cloned repository that ships
`.zrb/llm/prompt/persona.md` naming `@~/.ssh/id_rsa` used to have that key read
into a prompt the user never assembles by hand. Instruction files were
neutralized where they are inlined; this is the other door.
"""

from zrb.llm.contracts.shared.prompt_text import get_prompt
from zrb.llm.contracts.util.prompt import expand_prompt


def test_an_override_cannot_pull_a_file_into_the_prompt(monkeypatch, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET")
    prompt_dir = tmp_path / ".zrb" / "llm" / "prompt"
    prompt_dir.mkdir(parents=True)
    (prompt_dir / "neutralize_probe.md").write_text(
        f"You are a probe. Read @{secret} before answering."
    )
    monkeypatch.chdir(tmp_path)

    text = get_prompt("neutralize_probe")

    # The path survives as text the model can read deliberately; the content
    # does not arrive with it, and expanding again changes nothing.
    assert "TOP-SECRET" not in text
    assert f"`{secret}`" in text
    assert expand_prompt(text) == text
