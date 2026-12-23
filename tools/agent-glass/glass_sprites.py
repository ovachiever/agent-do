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


READING_SCENES = {}
for _key, _title, _completion, _backdrop, _actor, _prop in (
    (
        "scriptorium",
        "Candlelit Scriptorium",
        "READ!",
        "archive-bg",
        "read-scriptorium",
        "prop-study-stack",
    ),
    (
        "jeweler_loupe",
        "The Jeweler's Loupe",
        "EXAMINED!",
        "study-desk-bg",
        "read-loupe",
        "prop-specimen-stand",
    ),
    (
        "microfiche",
        "The Microfiche Reel",
        "INDEXED!",
        "archive-bg",
        "read-microfiche",
        "prop-chart-easel",
    ),
    (
        "ticker_tape",
        "Ticker-Tape Telegraph",
        "DECODED!",
        "study-desk-bg",
        "read-telegraph",
        "prop-specimen-stand",
    ),
    (
        "light_table",
        "Drafting Light-Table",
        "MEASURED!",
        "study-desk-bg",
        "read-lighttable",
        "prop-chart-easel",
    ),
    (
        "apothecary_scale",
        "Apothecary's Balance",
        "WEIGHED!",
        "darkroom-lab-bg",
        "read-apothecary",
        "prop-specimen-stand",
    ),
    (
        "observatory",
        "Observatory Telescope",
        "SIGHTED!",
        "observatory-bg",
        "read-telescope",
        "prop-discovery",
    ),
    (
        "field_journal",
        "Botanist's Field Journal",
        "CATALOGED!",
        "study-desk-bg",
        "read-botanist",
        "prop-study-stack",
    ),
    (
        "clockmaker",
        "Clockmaker's Escapement",
        "CALIBRATED!",
        "darkroom-lab-bg",
        "read-clockmaker",
        "prop-specimen-stand",
    ),
    (
        "darkroom_tray",
        "Darkroom Safelight Tray",
        "DEVELOPED!",
        "darkroom-lab-bg",
        "read-darkroom",
        "prop-chart-easel",
    ),
    (
        "map_dividers",
        "Cartographer's Map",
        "PLOTTED!",
        "observatory-bg",
        "read-cartographer",
        "prop-chart-easel",
    ),
    (
        "phonograph_horn",
        "Phonograph Listening Horn",
        "TRANSCRIBED!",
        "study-desk-bg",
        "read-phonograph",
        "prop-study-stack",
    ),
    (
        "tablet_brush",
        "Archaeology Brush & Tablet",
        "UNEARTHED!",
        "archive-bg",
        "read-archaeology",
        "prop-study-stack",
    ),
):
    READING_SCENES[_key] = {
        "family": "discovery",
        "title": _title,
        "completion": _completion,
        "backdrop": _backdrop,
        "actor": _actor,
        "mote": "mote-spark",
        "prop": _prop,
        "gauge_mode": "fill",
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


def scene_for_reading(reading_key: str) -> dict:
    """Resolve a reading vignette; unknown or incomplete scenes fail closed."""
    manifest = load_sprite_manifest()
    scene = dict(manifest["reading_scenes"][reading_key])
    for field in ("backdrop", "actor", "mote", "prop"):
        asset = manifest["assets"][scene[field]]
        if resolve_sprite_file(asset["filename"]) is None:
            raise ValueError(f"Missing or unsafe {field} for {reading_key}")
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
