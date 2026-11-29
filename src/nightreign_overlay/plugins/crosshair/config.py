from __future__ import annotations

from nightreign_overlay.core.config import BoolOption, ConfigGroup, RangeOption


class CrosshairConfig(ConfigGroup):
    enabled = BoolOption(False)
    size = RangeOption(24, 8, 64)
    opacity = RangeOption(100, 20, 100)
