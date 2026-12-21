"""Shared, local Glass scene assets for native and web surfaces."""

from base64 import b64encode
from functools import lru_cache
import json
from pathlib import Path

SPRITES_DIR = Path(__file__).resolve().parent / "assets" / "sprites"
PROCESS_SCENES = {}
for _key, _family, _title, _completion in (
    ("explain", "discovery", "The Arcane Archive", "ILLUMINATED!"),
    ("synthesize", "discovery", "The Star Cartographer", "MAPPED!"),
    ("audit", "discovery", "The Truth Lantern", "VERIFIED!"),
    ("lineage", "discovery", "The Crystal Still", "PROVEN!"),
    ("restyle", "craft", "The Prism Atelier", "MASTERWORK!"),
    ("structure", "craft", "The Arcane Architect", "CONSTRUCTED!"),
    ("model_data", "craft", "The Clockwork Ledger", "BALANCED!"),
    ("draft", "craft", "The Rune Scribe", "INSCRIBED!"),
):
    PROCESS_SCENES[_key] = {
        "family": _family,
        "title": _title,
        "completion": _completion,
        "backdrop": "archive-bg" if _family == "discovery" else "atelier-bg",
        "actor": "scene-" + _key.replace("_", "-"),
        "mote": "mote-spark",
        "prop": "prop-discovery" if _family == "discovery" else "prop-craft",
        "gauge_mode": "fill",
    }
for _key, _title, _prop in (
    ("fit_line", "Line-Wrap Hydra", "boss-hydra"),
    ("cut_slop", "Slop Wyrm", "boss-wyrm"),
    ("fix_layout", "Layout Golem", "boss-golem"),
    ("fix_formula", "Formula Lich", "boss-lich"),
    ("reconcile_drift", "Drift Specter", "boss-specter"),
):
    PROCESS_SCENES[_key] = {
        "family": "battle",
        "title": _title,
        "completion": "VICTORY!",
        "backdrop": "arena-bg",
        "actor": "prism-hero",
        "mote": "prism-slash",
        "prop": _prop,
        "gauge_mode": "drain",
    }


def load_sprite_manifest() -> dict:
    return json.loads((SPRITES_DIR / "sprites.json").read_text())


def scene_for_process(process_key: str) -> dict:
    """Resolve a canonical process; unknown or incomplete scenes fail closed."""
    manifest = load_sprite_manifest()
    scene = dict(manifest["processes"][process_key])
    for field in ("backdrop", "actor", "mote", "prop"):
        asset = manifest["assets"][scene[field]]
        if resolve_sprite_file(asset["filename"]) is None:
            raise ValueError(f"Missing or unsafe {field} for {process_key}")
    return scene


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
