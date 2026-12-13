"""The public surface of the remote inventory: hosts, targets, and both registries."""

from zrb.remote.inventory import (
    Host,
    Inventory,
    Target,
    host_inventory,
    target_inventory,
)

__all__ = ["Host", "Target", "Inventory", "host_inventory", "target_inventory"]
