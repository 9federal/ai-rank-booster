"""GeoLab business callbacks and report components."""

from .competitor_extraction import competitors
from .features_and_pricing import comparison
from .recommendations import actions

__all__ = ["actions", "comparison", "competitors"]
