"""Shared, local Glass boss assets for native and web surfaces."""

from base64 import b64encode
from functools import lru_cache
import json
from pathlib import Path

SPRITES_DIR = Path(__file__).resolve().parent / "assets" / "sprites"


def load_sprite_manifest() -> dict:
    return json.loads((SPRITES_DIR / "sprites.json").read_text())


def boss_key_for_name(boss_name: str) -> str:
    for name in ("hydra", "wyrm", "lich", "specter"):
        if name in boss_name.casefold():
            return f"boss-{name}"
    return "boss-golem"


def resolve_sprite_file(filename: str) -> Path | None:
    """Only serve a real PNG directly inside the asset directory, never a link out."""
    if (
        not filename
        or "/" in filename
        or "\\" in filename
        or "\x00" in filename
        or Path(filename).suffix != ".png"
    ):
        return None
    try:
        path = (SPRITES_DIR / filename).resolve()
    except (OSError, RuntimeError):
        return None
    if path.parent != SPRITES_DIR.resolve() or not path.is_file():
        return None
    return path


@lru_cache(maxsize=1)
def _sprite_data_urls() -> dict[str, str]:
    urls = {}
    for key, asset in load_sprite_manifest()["assets"].items():
        path = resolve_sprite_file(asset["filename"])
        if path is None:
            raise ValueError(f"Missing or unsafe sprite file for {key}")
        urls[key] = "data:image/png;base64," + b64encode(path.read_bytes()).decode(
            "ascii"
        )
    return urls


def sprite_data_urls() -> dict[str, str]:
    # Callers may customize their own mapping without corrupting the shared cache.
    return dict(_sprite_data_urls())
