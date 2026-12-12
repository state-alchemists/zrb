"""The usage_log package re-exports the names every caller imports."""

import zrb.llm.contracts.shared.usage_log as usage_log
from zrb.llm.contracts.shared.usage_log.model import UsageRecord
from zrb.llm.contracts.shared.usage_log.store import record_usage


def test_the_package_reexports_the_record_and_its_writer():
    assert usage_log.UsageRecord is UsageRecord
    assert usage_log.record_usage is record_usage
    assert usage_log.as_int is not None


def test_the_package_keeps_the_component_vocabulary():
    assert usage_log.COMPONENT_MAIN == "main_agent"
    assert usage_log.KIND_TURN == "turn"
