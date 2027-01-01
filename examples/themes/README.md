# Theme Examples

Docs: [Chat TUI Configuration](../../docs/configuration/llm-tui.md)

Two ways to customize `zrb llm chat` and CLI colors: **shell theme scripts** that export `ZRB_LLM_UI_STYLE_*` environment variables, and **registered Python themes** using `register_theme` + `ZRB_THEME`.

For the built-in palettes, `export ZRB_THEME=dark` (default) or `export ZRB_THEME=light` needs no script at all. See [Chat TUI Configuration](../../docs/configuration/llm-tui.md) for every style knob.

## Custom Python theme (`monokai/`)

[`monokai/`](monokai/README.md) registers a partial `"monokai"` palette in `zrb_init.py` with `register_theme("monokai", {...})` and selects it via `ZRB_THEME=monokai`. Omitted knobs inherit their `dark` defaults, and any explicit `ZRB_LLM_UI_STYLE_*` / `ZRB_CLI_*` env var still overrides the theme.

```bash
cd examples/themes/monokai
ZRB_THEME=monokai zrb llm chat
```

## Shell theme scripts

Each script defines a shell function and auto-applies it when sourced. Because these export explicit `ZRB_LLM_UI_STYLE_*` environment variables, they override `ZRB_THEME`.

| Script | Function | Purpose |
|---|---|---|
| `zrb-theme-dark.sh` | `zrb_theme_dark` | Dark terminal palette matching the built-in `dark` LLM UI defaults |
| `zrb-theme-light.sh` | `zrb_theme_light` | Light/white terminal background palette with dark text and muted borders |
| `zrb-theme-high-contrast.sh` | `zrb_theme_high_contrast` | Pure black/white and bold ANSI colors for projectors or high-contrast viewing |

Usage:

```bash
source examples/themes/zrb-theme-light.sh
zrb llm chat
```
