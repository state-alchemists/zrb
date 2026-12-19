"""Tests for top-level configuration mixins under `zrb.config.mixins`."""

from zrb.config.config import Config
from zrb.config.mixins.foundation import FoundationMixin
from zrb.config.mixins.hooks import HooksMixin
from zrb.config.mixins.web import WebMixin


def test_config_inherits_top_level_mixins():
    assert issubclass(Config, FoundationMixin)
    assert issubclass(Config, HooksMixin)
    assert issubclass(Config, WebMixin)
