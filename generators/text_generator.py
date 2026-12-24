"""Load YAML ad templates and build unique local listing copy."""

from __future__ import annotations

import random
from pathlib import Path
from typing import Any

import yaml


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}
MIN_VARIANTS = 10


class TextGeneratorError(Exception):
    """Raised when templates, config, or images cannot be used."""


class TextGenerator:
    """Build one ad dict from category templates, location, and offer."""

    def __init__(
        self,
        templates_dir: str | Path,
        images_dir: str | Path,
        business: dict[str, Any],
        rng: random.Random | None = None,
    ) -> None:
        self.templates_dir = Path(templates_dir)
        self.images_dir = Path(images_dir)
        self.business = business
        self.rng = rng or random.Random()

        if not self.templates_dir.is_dir():
            raise TextGeneratorError(f"Templates folder not found: {self.templates_dir}")

    def available_categories(self) -> list[str]:
        """Return category names that have a YAML template."""
        names = sorted(
            path.stem
            for path in self.templates_dir.glob("*.yaml")
            if path.is_file()
        )
        return names

    def load_template(self, category: str) -> dict[str, Any]:
        """Load and validate one category YAML file."""
        category = self._normalize_category(category)
        path = self.templates_dir / f"{category}.yaml"
        if not path.is_file():
            known = ", ".join(self.available_categories()) or "(none)"
            raise TextGeneratorError(
                f"No template for category '{category}'. Available: {known}"
            )
        try:
            with path.open("r", encoding="utf-8") as handle:
                data = yaml.safe_load(handle) or {}
        except yaml.YAMLError as exc:
            raise TextGeneratorError(f"Invalid YAML in {path}: {exc}") from exc
        except OSError as exc:
            raise TextGeneratorError(f"Cannot read template {path}: {exc}") from exc

        if not isinstance(data, dict):
            raise TextGeneratorError(f"Template {path} must be a YAML mapping")

        titles = self._require_string_list(data, "titles", path)
        descriptions = self._require_string_list(data, "descriptions", path)
        offers = self._optional_string_list(data, "offers")
        locations = self._optional_string_list(data, "locations")

        if len(titles) < MIN_VARIANTS or len(descriptions) < MIN_VARIANTS:
            raise TextGeneratorError(
                f"Template {path.name} needs at least {MIN_VARIANTS} titles "
                f"and {MIN_VARIANTS} descriptions "
                f"(found {len(titles)} titles, {len(descriptions)} descriptions)"
            )

        return {
            "path": path,
            "category": category,
            "titles": titles,
            "descriptions": descriptions,
            "offers": offers,
            "locations": locations,
        }

    def generate(
        self,
        category: str,
        location: str | None = None,
        platform: str = "manual",
    ) -> dict[str, Any]:
        """Return a ready ad dict: title, description, location, offer, images."""
        template = self.load_template(category)
        title = self.rng.choice(template["titles"])
        body = self.rng.choice(template["descriptions"])
        offer = (
            self.rng.choice(template["offers"])
            if template["offers"]
            else "Free estimate - no obligation"
        )
        resolved_location = self._resolve_location(location, template["locations"])
        images = self.load_images(template["category"])

        description = self._compose_description(
            body=body,
            offer=offer,
            location=resolved_location,
        )
        title = self._fill_placeholders(title, resolved_location)
        variations_count = (
            len(template["titles"])
            * len(template["descriptions"])
            * max(len(template["offers"]), 1)
            * max(len(template["locations"]), 1)
        )
        template_used = (
            f"{template['path'].name}|title={title}|offer={offer}|location={resolved_location}"
        )

        return {
            "platform": platform,
            "category": template["category"],
            "title": title.strip(),
            "description": description.strip(),
            "location": resolved_location,
            "offer": offer,
            "images": images,
            "template_used": template_used,
            "variations_count": variations_count,
            "status": "pending",
        }

    def load_images(self, category: str) -> list[str]:
        """Return local photo paths for a category folder, if any exist."""
        category = self._normalize_category(category)
        category_folder = self.images_dir / category
        # Prefer category photos. Fall back to general only when that folder is empty.
        folders = [category_folder]
        if not self._folder_has_images(category_folder):
            folders.append(self.images_dir / "general")
        found: list[str] = []
        seen: set[str] = set()
        for folder in folders:
            if not folder.is_dir():
                continue
            try:
                candidates = sorted(folder.iterdir())
            except OSError as exc:
                raise TextGeneratorError(f"Cannot read images folder {folder}: {exc}") from exc
            for path in candidates:
                if not path.is_file():
                    continue
                if path.suffix.lower() not in IMAGE_EXTENSIONS:
                    continue
                resolved = str(path.resolve())
                if resolved in seen:
                    continue
                seen.add(resolved)
                found.append(str(path))
        return found

    def _folder_has_images(self, folder: Path) -> bool:
        """Return True when a folder contains at least one supported image."""
        if not folder.is_dir():
            return False
        try:
            return any(
                path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS
                for path in folder.iterdir()
            )
        except OSError as exc:
            raise TextGeneratorError(f"Cannot read images folder {folder}: {exc}") from exc

    def _compose_description(self, body: str, offer: str, location: str) -> str:
        """Join description, location, offer, and contact lines."""
        filled = self._fill_placeholders(body, location)
        parts = [filled.rstrip(), "", f"Location: {location}", f"Offer: {offer}"]
        phone = str(self.business.get("phone") or "").strip()
        email = str(self.business.get("email") or "").strip()
        website = str(self.business.get("website") or "").strip()
        quote_url = str(self.business.get("quote_url") or "").strip()
        name = str(self.business.get("name") or "").strip()
        contact_bits = [bit for bit in (name, phone, email, website, quote_url) if bit]
        if contact_bits:
            parts.extend(["", "Contact: " + " | ".join(contact_bits)])
        return "\n".join(parts)

    def _fill_placeholders(self, text: str, location: str) -> str:
        """Replace [PHONE], [EMAIL], [WEBSITE], [QUOTE], [LOCATION], and [BUSINESS] tokens."""
        replacements = {
            "[PHONE]": str(self.business.get("phone") or "[PHONE]"),
            "[EMAIL]": str(self.business.get("email") or "[EMAIL]"),
            "[WEBSITE]": str(self.business.get("website") or "[WEBSITE]"),
            "[QUOTE]": str(self.business.get("quote_url") or self.business.get("website") or "[QUOTE]"),
            "[LOCATION]": location,
            "[BUSINESS]": str(self.business.get("name") or "Kestar Property Services"),
        }
        result = text
        for token, value in replacements.items():
            result = result.replace(token, value)
        return result

    def _resolve_location(
        self, requested: str | None, template_locations: list[str]
    ) -> str:
        """Match a short city name to a configured location string."""
        pool = template_locations or list(self.business.get("locations") or [])
        if not requested:
            if pool:
                return self.rng.choice(pool)
            return "Vaughan, ON"

        needle = requested.strip().lower()
        search_space = pool + list(self.business.get("locations") or [])
        for candidate in search_space:
            hay = candidate.lower()
            if needle == hay or needle in hay or hay.startswith(needle):
                return candidate
        # Keep the operator-supplied location even if it is not in the list.
        return requested.strip()

    @staticmethod
    def _normalize_category(category: str) -> str:
        value = (category or "").strip().lower()
        if not value:
            raise TextGeneratorError("Category is required")
        return value

    @staticmethod
    def _require_string_list(data: dict[str, Any], key: str, path: Path) -> list[str]:
        values = data.get(key)
        if not isinstance(values, list) or not values:
            raise TextGeneratorError(f"Template {path} is missing a non-empty '{key}' list")
        cleaned = [str(item).strip() for item in values if str(item).strip()]
        if not cleaned:
            raise TextGeneratorError(f"Template {path} has an empty '{key}' list")
        return cleaned

    @staticmethod
    def _optional_string_list(data: dict[str, Any], key: str) -> list[str]:
        values = data.get(key) or []
        if not isinstance(values, list):
            raise TextGeneratorError(f"Template field '{key}' must be a list")
        return [str(item).strip() for item in values if str(item).strip()]
