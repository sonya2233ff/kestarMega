"""Posters for Kijiji and Facebook Marketplace (Playwright automation)."""

from posters.base import BasePoster
from posters.kijiji import KijijiPoster
from posters.facebook import FacebookMarketplacePoster
from posters.vision import VisionFallbackError

__all__ = ["BasePoster", "KijijiPoster", "FacebookMarketplacePoster", "VisionFallbackError"]
