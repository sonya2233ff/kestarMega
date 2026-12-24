"""Posters for Kijiji and Facebook Marketplace (Playwright automation)."""

from posters.base import BasePoster
from posters.kijiji import KijijiPoster
from posters.facebook import FacebookMarketplacePoster

__all__ = ["BasePoster", "KijijiPoster", "FacebookMarketplacePoster"]
