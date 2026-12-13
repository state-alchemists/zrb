"""The LSP config surface, re-exported from the module that owns each part.

`server_config` states what one server is, `builtin_servers` lists the ones zrb
ships, `path_probe` answers which bare names exist on ``$PATH``, and `registry`
holds the user overrides, the detection and the process-wide instance. Callers
keep importing from this path.
"""

from zrb.llm.capabilities.lsp.builtin_servers import LSP_SERVER_CONFIGS
from zrb.llm.capabilities.lsp.registry import (
    LSPServerConfigRegistry,
    detect_available_lsp_servers,
    detect_language_from_file,
    get_lsp_config_for_file,
    lsp_server_configs,
)
from zrb.llm.capabilities.lsp.server_config import LSPServerConfig

__all__ = [
    "LSP_SERVER_CONFIGS",
    "LSPServerConfig",
    "LSPServerConfigRegistry",
    "detect_available_lsp_servers",
    "detect_language_from_file",
    "get_lsp_config_for_file",
    "lsp_server_configs",
]
