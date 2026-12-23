#!/usr/bin/env python3
"""Generate Glass's scene assets with Nano Banana 3 and the native packer.

Raw generations, prompts and receipts stay under .dev/glass-sprites; only a
complete, validated asset set is published. No third-party image libraries.
"""

from datetime import datetime, timezone
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

from glass_sprites import PROCESS_SCENES, READING_SCENES, SPRITES_DIR

ROOT = Path(__file__).resolve().parents[2]
MODEL = "google/gemini-nano-banana-3"
BOSSES = {
    "Layout Golem": "boss-golem",
    "Line-Wrap Hydra": "boss-hydra",
    "Slop Wyrm": "boss-wyrm",
    "Formula Lich": "boss-lich",
    "Drift Specter": "boss-specter",
}
SUBJECTS = {
    "read-scriptorium": "Candlelit Scriptorium scholar facing RIGHT, sapphire robe, silver spectacles and amber sash, holding a leather codex and quill directly in hand. Poses: reading closed-in codex; opening luminous pages; tracing a passage with quill; lifting the fully read open codex.",
    "read-loupe": "Jeweler facing RIGHT, sapphire waistcoat, silver apron and amber cuffs, holding a brass jeweler's loupe and blue gemstone directly in hand. Poses: lifting gemstone; bringing loupe to eye; leaning forward examining facets; lowering loupe with gemstone gleaming.",
    "read-microfiche": "Microfiche archivist facing RIGHT, sapphire coat, silver collar and amber gloves, holding a compact brass microfiche viewer with attached reel directly in hand. Poses: inspecting reel; feeding reel into viewer; peering into cyan-lit viewer; turning indexed reel with satisfied posture.",
    "read-telegraph": "Telegraph analyst facing RIGHT, sapphire vest, silver sleeves and amber visor, holding a compact brass telegraph and attached ticker spool directly in hand. Poses: studying spool; pulling a short connected paper strip; leaning toward decoded abstract marks; holding up the indexed strip still attached to the spool.",
    "read-lighttable": "Drafting analyst facing RIGHT, sapphire smock, silver cuffs and amber belt, holding a portable cyan light-table board and brass ruler directly in hand. Poses: cradling dim board; tilting illuminated tracing board; measuring parchment with ruler; presenting aligned glowing drawing.",
    "read-apothecary": "Apothecary facing RIGHT, sapphire tunic, silver apron and amber scarf, holding a miniature brass balance with attached pans directly in hand. Poses: inspecting tilted balance; adjusting one pan; watching pans settle level; raising balanced specimen with gentle cyan glint.",
    "read-telescope": "Observatory astronomer facing RIGHT, sapphire star cloak, silver trim and amber cap, holding a brass telescope directly in hand. Poses: examining collapsed telescope; extending telescope; sighting upward through eyepiece; lowering telescope and consulting a small chart held against the body.",
    "read-botanist": "Botanist facing RIGHT, sapphire field jacket, silver satchel and amber hat, holding a field journal and attached pressed leaf directly in hand. Poses: studying leaf on journal; opening field notes; sketching leaf with quill; displaying cataloged leaf across open journal.",
    "read-clockmaker": "Clockmaker facing RIGHT, sapphire overalls, silver spectacles and amber apron, holding a brass escapement mechanism and precision tool directly in hand. Poses: inspecting small gear assembly; raising assembly to spectacles; adjusting escapement with tool; displaying calibrated cyan-lit mechanism.",
    "read-darkroom": "Darkroom technician facing RIGHT, sapphire coat, silver gloves and amber goggles, holding a small developing tray with print and tongs directly in hand. Poses: inspecting dim tray; rocking tray gently; lifting connected print edge with tongs; tilting developed cyan-and-amber image toward eye.",
    "read-cartographer": "Cartographer facing RIGHT, sapphire cape, silver cuffs and amber belt, holding a parchment map board and brass dividers directly in hand. Poses: studying rolled map against board; opening map; measuring distance with dividers; displaying plotted cyan route on map.",
    "read-phonograph": "Listening archivist facing RIGHT, sapphire frock coat, silver collar and amber ear cushion, holding a compact brass phonograph with attached listening horn directly in hand. Poses: inspecting cylinder; turning attached crank; leaning ear toward horn; holding indexed cylinder against the phonograph.",
    "read-archaeology": "Archaeologist facing RIGHT, sapphire expedition coat, silver clasp and amber scarf, holding a stone tablet and soft brush directly in hand. Poses: inspecting dusty tablet; brushing its upper edge; carefully revealing cyan carved abstract shapes; displaying cleaned tablet close to chest.",
    "prop-study-stack": "Carved wooden lectern-pedestal holding stacked leather-bound codices, brass inkwell and glowing cyan bookmark ribbons connected to the stand. Poses: resting codex stack; ribbon lifting; pages fanning with cyan-gold glint; illuminated open spread. One connected primary silhouette per pose, zero detached floating islands.",
    "prop-specimen-stand": "Brass laboratory bench pedestal holding crystalline vials, ticker-tape spool and swiveling magnifying arm connected as one silhouette. Poses: resting instruments; lens arm swiveling; crystal chiming with cyan glow; aligned radiant specimen. One connected primary silhouette per pose, zero detached floating islands.",
    "prop-chart-easel": "Carved tabletop map and blueprint easel with pinned parchment scroll, brass divider arm and warm amber clip lamp connected as one silhouette. Poses: pinned parchment; divider pivoting; cyan grid lines lighting across parchment; radiant indexed chart. One connected primary silhouette per pose, zero detached floating islands.",
    "scene-explain": "Prism Scholar facing RIGHT: sapphire-and-silver robed scholar with glowing cyan tome. Poses: reading open book; turning luminous page with cyan spark; raising hand channeling rune light; holding radiant codex high.",
    "scene-synthesize": "Star Cartographer facing RIGHT: sapphire navigator in starry cloak with brass sextant and glowing scroll. Poses: sighting through sextant; unrolling star map; projecting cyan astrolabe arc rightward; raising completed constellation chart.",
    "scene-audit": "Truth Investigator facing RIGHT: cloaked sapphire detective with cyan lantern and brass magnifying lens. Poses: sweeping lantern low; raising lantern beam forward; peering through lens with gold glint; holding blazing truth lantern aloft.",
    "scene-lineage": "Formula Chemist facing RIGHT: sapphire-robed apothecary with emerald-and-cyan glass flasks. Poses: inspecting emerald vial; pouring cyan reagent between flasks; swirling bright distillation reaction; holding pure crystallized cyan prism high.",
    "scene-restyle": "Prism Painter facing RIGHT: sapphire artist with cyan-and-gold paintbrush and palette. Poses: mixing luminous color; sweeping upward cyan brush arc; flourishing gold-and-violet stroke rightward; proud finished pose holding radiant brush.",
    "scene-structure": "Arcane Architect facing RIGHT: sapphire master builder with cyan T-square and rune mallet. Poses: studying cyan architectural plan; gesturing upward levitation lift; locking stone keystone with cyan spark; confident finished master-builder stance.",
    "scene-model-data": "Clockwork Gearwright facing RIGHT: sapphire machinist with golden cogwheel wrench and cyan abacus. Poses: adjusting brass gear; turning interlocking golden cogwheel; sliding cyan abacus beads; raising spinning golden gear in triumph.",
    "scene-draft": "Rune Scribe facing RIGHT: sapphire calligrapher with radiant cyan feather quill and scroll. Poses: dipping glowing quill; sweeping luminous ink stroke rightward; flourishing golden-cyan abstract ink marks (no letters); presenting finished glowing scroll.",
    "prop-discovery": "Astral Orrery: brass-and-sapphire celestial orrery stand with orbiting glowing cyan rune scrolls. Four successive poses: gentle spin; wider orbital glow; aligning luminous constellation; bright locked constellation glow. Keep each stand and its orbiting objects one connected primary silhouette.",
    "prop-craft": "Arcane Easel and Prism Pedestal: carved sapphire pedestal assembling golden gears and cyan crystal shards. Four successive poses: loose arrangement; assembling gears; aligning crystal; gleaming finished jewel-prism. Connect floating pieces to the pedestal with visible cyan energy ribbons, forming one primary silhouette per pose.",
    "mote-spark": "Four successive clusters of warm gold-and-cyan pixel rune sparks travelling RIGHT: gathering glow; drifting stream; bright drifting cluster; radiant spark bloom. Each cluster occupies roughly 48x48 in a 64x64 cell. Within each pose connect sparks with visible cyan and gold energy trails, forming one primary silhouette.",
    "prism-hero": (
        "Prism Hero facing RIGHT: armored sapphire-and-silver knight with a radiant "
        "cyan crystal broadsword (#38BDF8 / #BAE6FD) and navy cape. Poses: "
        "ready combat stance sword raised; forward lunge diagonal overhead sword "
        "slash with cyan arc; follow-through slash releasing energy with billowing "
        "cape; triumphant victory holding glowing sword aloft."
    ),
    "prism-slash": (
        "Prism Slash travelling RIGHT: razor-sharp crescent cyan-and-white sword "
        "wave projectile. Four successive poses expanding into a wide streaking "
        "energy arc with pixel sparks. Each projectile should occupy roughly "
        "48x48 pixels when placed inside a 64x64 game cell."
    ),
    "boss-hydra": (
        "Line-Wrap Hydra facing LEFT: menacing three-headed serpentine arcane "
        "sea-hydra, deep indigo and emerald-teal scales, glowing amber eyes and "
        "fangs. Poses: menacing coiled idle; heads rearing back telegraphing strike; "
        "triple-head lunging bite leftward; staggering hit/recoil."
    ),
    "boss-wyrm": (
        "Slop Wyrm facing LEFT: winged eldritch shadow dragon-wyrm, dark "
        "obsidian-indigo scales, glowing toxic-lime and gold chest plates. Poses: "
        "hovering menacing idle; wings raised roaring; forward claw/breath strike "
        "leftward; staggering hit/recoil."
    ),
    "boss-golem": (
        "Layout Golem facing LEFT: towering ancient basalt-and-iron rune "
        "mech-golem, fiery-amber rune fissures in chest, heavy gauntlets. Poses: "
        "heavy guard stance; fist raised charging runes; ground-slam punch "
        "leftward; staggering hit/recoil."
    ),
    "boss-lich": (
        "Formula Lich facing LEFT: floating skeletal arch-lich in dark royal-blue "
        "and gold tattered vestments with glowing emerald ledger-crystal staff. "
        "Poses: floating menacing idle; raising staff channeling spell; casting "
        "arcane bolt leftward; staggering hit/recoil."
    ),
    "boss-specter": (
        "Drift Specter facing LEFT: eerie horned phantom wraith in midnight-teal "
        "tattered spectral cloak with glowing cyan/amber soul lantern and curved "
        "spirit saber. Poses: hovering spectral idle; cloak flaring telegraph; "
        "sweeping spectral slash leftward; staggering hit/recoil."
    ),
}
STYLE = (
    "Authentic 16-bit SNES/GBA RPG pixel art, Chrono Trigger and Sea of Stars "
    "caliber. Crisp dark one-pixel outlines, rich pixel shading, hard pixel "
    "edges. No anti-aliased blur, text, labels, UI boxes, grids or frames. "
)
ARENA_PROMPT = STYLE + (
    "Wide midnight-sapphire arcane crystal battleground (#060E1C to #122B4D): "
    "deep starlit night sky, gothic crystal columns, subtle glowing cyan runes, "
    "clean flat dark flagged stone battle floor. No characters. Compose the "
    "complete arena inside the CENTRAL 5:1 horizontal band of the 16:9 canvas: "
    "that centered band will be cropped to 560x112. The floor occupies exactly "
    "the bottom 20/112 of that band. Continue dark scenery outside the band "
    "without borders. Fully opaque background."
)
BACKDROP_COMPOSITION = (
    "No characters. Compose inside the CENTRAL 5:1 horizontal band of the 16:9 "
    "canvas, cropped to 560x112. A flat dark stone floor occupies the bottom "
    "20px of that band. Continue dark scenery outside the band without borders. "
    "Fully opaque background."
)
BACKDROPS = {
    "study-desk-bg": STYLE
    + "Wide cozy midnight-sapphire and warm mahogany scholar's reading room (#071122 to #173256), warm amber banker lamps, tall wooden bookcases and starlight study windows. "
    + BACKDROP_COMPOSITION,
    "observatory-bg": STYLE
    + "Wide midnight-sapphire brass dome observatory (#050D1A to #122B4E), open starlit dome slit, celestial brass rings and indigo star charts. "
    + BACKDROP_COMPOSITION,
    "darkroom-lab-bg": STYLE
    + "Wide cozy midnight-sapphire and warm amber safelight workshop (#08101E to #182B49), glowing amber safelight lamps, glass specimen shelves and hanging inspection frames. "
    + BACKDROP_COMPOSITION,
    "arena-bg": ARENA_PROMPT,
    "archive-bg": STYLE
    + "Wide midnight-sapphire arcane crystal observatory and starlit candlelit library (#060E1C to #142F54), glowing cyan bookcases and arched star windows. "
    + BACKDROP_COMPOSITION,
    "atelier-bg": STYLE
    + "Wide sapphire-and-amber stained-glass artisan guildhall and studio (#081326 to #163258), glowing cyan drafting runes and warm amber lamps. "
    + BACKDROP_COMPOSITION,
}
ASSET_KEYS = (*BACKDROPS, *SUBJECTS)


def mode_for(key: str) -> str:
    return (
        "arena"
        if key in BACKDROPS
        else "projectile" if key in {"prism-slash", "mote-spark"} else "fighter"
    )


def prompt_for(key: str) -> str:
    if key in BACKDROPS:
        return BACKDROPS[key]
    return (
        STYLE
        + SUBJECTS[key]
        + (
            " Cozy non-combat studying vignette, sapphire/silver/amber artisan attire. "
            "Signature reading instrument held directly in hand in every pose. "
            "One connected primary silhouette per pose, zero detached floating islands. "
            if key.startswith("read-")
            else ""
        )
        + (
            " Completely flat solid uniform #FF00FF pure magenta background. "
            "Exactly ONE horizontal row of FOUR well-separated full-body side-view "
            "poses, evenly spaced in reading order. All poses fully inside the image "
            "with generous empty margins and gaps, no touching or overlap. Keep "
            "character scale consistent. No ground shadows, floor lines, gradients, "
            "frame borders, grid lines, numbers, or magenta/pink hues on the subject. "
            "Keep detached sparks/accessories close to their own pose (within 32px "
            "at 2K), away from other poses."
        )
    )


def build(
    *,
    resume: Path | None = None,
    reject: str | None = None,
    reason: str | None = None,
    only: str | None = None,
    force: bool = False,
    media_call=None,
    run=subprocess.run,
) -> Path:
    if reject and (resume is None or reject not in ASSET_KEYS or not reason):
        raise ValueError(
            "Visual rejection requires --resume, a known asset and --reason"
        )
    if only is not None and only not in ASSET_KEYS:
        raise ValueError(f"Unknown asset: {only}")
    if only and force:
        raise ValueError("Choose --only or --force, not both")
    if reject and only and reject != only:
        raise ValueError("--only must match the rejected asset")

    work = resume or ROOT / ".dev" / "glass-sprites" / datetime.now(
        timezone.utc
    ).strftime("%Y%m%dT%H%M%S.%fZ")
    if resume is not None and not work.is_dir():
        raise ValueError("Resume requires an existing generation evidence directory")
    work.mkdir(parents=True, exist_ok=resume is not None)
    review_path = work / "reviews.json"
    reviews = json.loads(review_path.read_text()) if review_path.exists() else {}
    if reject:
        attempts = [
            attempt
            for attempt in range(1, 4)
            if (work / f"{reject}-{attempt}.prompt.txt").exists()
        ]
        if not attempts:
            raise ValueError("Cannot reject an asset that has not been generated")
        reviews[reject] = {"through_attempt": max(attempts), "reason": reason}
        review_path.write_text(json.dumps(reviews, indent=2) + "\n")
    # A reviewed-out generation cannot remain on the serving path, even if the
    # replacement fails. Archive it intact; unrelated prior runs stay untouched.
    current_manifest = SPRITES_DIR / "sprites.json"
    if reviews and current_manifest.exists():
        current = json.loads(current_manifest.read_text())
        for key, review in reviews.items():
            rejected_hashes = set()
            for attempt in range(1, review["through_attempt"] + 1):
                receipt_path = work / f"{key}-{attempt}.receipt.json"
                if receipt_path.exists():
                    rejected_hashes.add(
                        json.loads(receipt_path.read_text())["source_sha256"]
                    )
            if current["assets"].get(key, {}).get("source_sha256") in rejected_hashes:
                archive = work / (
                    "rejected-assets-"
                    + datetime.now(timezone.utc).strftime("%H%M%S.%f")
                )
                archive.mkdir()
                rejected_file = SPRITES_DIR / f"{key}.png"
                if rejected_file.exists():
                    rejected_file.rename(archive / rejected_file.name)
                shutil.copy2(current_manifest, archive / "sprites.json")
    staged = work / "packed"
    staged.mkdir(exist_ok=True)
    packer = work / "sprite-packer"
    run(
        [
            "swiftc",
            "-O",
            str(Path(__file__).with_name("sprite_packer.swift")),
            "-o",
            str(packer),
        ],
        check=True,
        timeout=240,
    )
    assets = {}
    current = (
        json.loads(current_manifest.read_text())
        if current_manifest.exists()
        else {"assets": {}}
    )
    # Verify every preserved asset before any paid generation begins.
    for key in ASSET_KEYS:
        path = SPRITES_DIR / f"{key}.png"
        if force or key == only or key == reject:
            continue
        asset = current["assets"].get(key)
        if not path.exists():
            if only:
                raise ValueError(f"--only requires all other assets to exist: {key}")
            continue
        if (
            path.is_symlink()
            or not asset
            or asset.get("sha256") != hashlib.sha256(path.read_bytes()).hexdigest()
        ):
            raise ValueError(
                f"Existing asset is unverified: {key}; use --only {key} to replace it explicitly"
            )
        result = run(
            [str(packer), "verify-" + mode_for(key), str(path)],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if result.returncode:
            raise ValueError(
                f"Existing asset failed validation: {key}: {result.stderr.strip()}"
            )
        dimensions = json.loads(result.stdout)
        expected = {
            "filename": f"{key}.png",
            "width": dimensions["width"],
            "height": dimensions["height"],
            "frame_width": 560 if key in BACKDROPS else 64,
            "frame_height": 112 if key in BACKDROPS else 64,
            "frame_count": 1 if key in BACKDROPS else 4,
        }
        if any(asset.get(field) != value for field, value in expected.items()):
            raise ValueError(f"Existing asset metadata is invalid: {key}")
        shutil.copy2(path, staged / path.name)
        assets[key] = asset
        print(f"Preserving verified {key}", flush=True)
    for key in ASSET_KEYS:
        if key in assets:
            continue
        mode = mode_for(key)
        prompt = prompt_for(key)
        for attempt in range(1, 4):
            review = reviews.get(key)
            if review and attempt <= review["through_attempt"]:
                print(
                    f"Skipping visually rejected {key}, attempt {attempt}/3", flush=True
                )
                prompt = (
                    prompt_for(key) + " Visual review correction: " + review["reason"]
                )
                continue
            prompt_path = work / f"{key}-{attempt}.prompt.txt"
            receipt_path = work / f"{key}-{attempt}.receipt.json"
            source = work / f"{key}-{attempt}.source"
            if receipt_path.exists():
                saved = json.loads(receipt_path.read_text())
                if (
                    saved["model"] != MODEL.split("/", 1)[1]
                    or prompt_path.read_text() != prompt
                    or saved["source_sha256"]
                    != hashlib.sha256(source.read_bytes()).hexdigest()
                ):
                    raise RuntimeError(
                        f"Saved generation evidence changed for {key}-{attempt}"
                    )
                print(
                    f"Repacking saved {key}, attempt {attempt}/3 (no model call)",
                    flush=True,
                )
                response = saved
                images = [{"data": source.read_bytes()}]
            else:
                # A prompt without its receipt marks an interrupted call. Refuse
                # to spend another attempt without knowing whether it completed.
                if prompt_path.exists():
                    raise RuntimeError(
                        f"Incomplete generation receipt for {key}-{attempt}"
                    )
                print(f"Generating {key}, attempt {attempt}/3", flush=True)
                prompt_path.write_text(prompt)
                if media_call is None:
                    sys.path.insert(0, str(ROOT / "lib"))
                    from ai_router import media_call
                response = media_call(
                    "media",
                    prompt=prompt,
                    image_config={"aspectRatio": "16:9", "imageSize": "2K"},
                    response_modalities=["TEXT", "IMAGE"],
                    timeout=300,
                    model=MODEL,
                )
                if response.get("model") != MODEL.split("/", 1)[1]:
                    raise RuntimeError(
                        "Sprite generation returned a different model; refusing fallback"
                    )
                images = [
                    part
                    for part in response.get("images", [])
                    if part.get("mime_type", "").startswith("image/")
                ]
            if len(images) != 1:
                error = "Expected exactly one generated image"
            else:
                raw = images[0]["data"]
                if not source.exists():
                    source.write_bytes(raw)
                result = run(
                    [str(packer), mode, str(source), str(staged / f"{key}.png")],
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                receipt = {
                    "model": response["model"],
                    "attempt": attempt,
                    "source_sha256": hashlib.sha256(raw).hexdigest(),
                    "elapsed_ms": response.get("elapsed_ms"),
                    "usage": response.get("usage", {}),
                    "packer_exit": result.returncode,
                    "packer_output": result.stdout.strip(),
                    "packer_error": result.stderr.strip(),
                }
                if not receipt_path.exists():
                    receipt_path.write_text(json.dumps(receipt, indent=2) + "\n")
                packer_digest = hashlib.sha256(
                    Path(__file__).with_name("sprite_packer.swift").read_bytes()
                ).hexdigest()
                (work / f"{key}-{attempt}.pack-{packer_digest[:12]}.json").write_text(
                    json.dumps(receipt, indent=2) + "\n"
                )
                if result.returncode == 0:
                    dimensions = json.loads(result.stdout)
                    assets[key] = {
                        "filename": f"{key}.png",
                        "width": dimensions["width"],
                        "height": dimensions["height"],
                        "frame_width": 560 if mode == "arena" else 64,
                        "frame_height": 112 if mode == "arena" else 64,
                        "frame_count": 1 if mode == "arena" else 4,
                        "sha256": hashlib.sha256(
                            (staged / f"{key}.png").read_bytes()
                        ).hexdigest(),
                        "source_sha256": receipt["source_sha256"],
                        "generation_attempt": attempt,
                    }
                    break
                error = result.stderr.strip()
            if attempt == 3:
                raise RuntimeError(
                    f"{key}: extraction failed after 3 attempts: {error}"
                )
            print(f"Rejected {key}: {error}", flush=True)
            prompt = prompt_for(key) + (
                " Previous sheet was rejected: " + error + ". Correct this: "
                "exactly four large separate complete poses, one row, all "
                "accessories connected or very close, plain magenta only around them."
            )
        else:
            raise RuntimeError(f"{key}: all 3 generation attempts have been rejected")
    manifest = {
        "version": 2,
        "model": MODEL,
        "frame_width": 64,
        "frame_height": 64,
        "frame_count": 4,
        "bosses": BOSSES,
        "processes": PROCESS_SCENES,
        "reading_scenes": READING_SCENES,
        "assets": assets,
    }
    (staged / "sprites.json").write_text(json.dumps(manifest, indent=2) + "\n")
    # Publishing starts only after the complete set passes extraction. Preserve
    # previous assets in the run's evidence directory when explicitly rebuilding.
    SPRITES_DIR.parent.mkdir(parents=True, exist_ok=True)
    previous = work / "previous"
    if SPRITES_DIR.exists():
        # Archive whole generations and install a complete directory. During
        # the rename interval readers fail closed instead of seeing mixed PNGs.
        if previous.exists():
            previous = work / (
                "previous-" + datetime.now(timezone.utc).strftime("%H%M%S.%f")
            )
        SPRITES_DIR.rename(previous)
    try:
        staged.rename(SPRITES_DIR)
    except OSError:
        if previous.exists() and not SPRITES_DIR.exists():
            previous.rename(SPRITES_DIR)
        raise
    print(
        f"Saved {len(assets)} sprites and manifest to {SPRITES_DIR}; receipts: {work}",
        flush=True,
    )
    return work


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--resume",
        type=Path,
        help="Repack saved generations and continue within their original three-attempt budget",
    )
    parser.add_argument(
        "--reject",
        choices=ASSET_KEYS,
        help="Reject a generated asset after visual review; consumes only remaining attempts",
    )
    parser.add_argument(
        "--reason", help="Visual defect and correction for the next generation"
    )
    parser.add_argument(
        "--only",
        choices=ASSET_KEYS,
        help="Explicitly regenerate one asset; preserve all others",
    )
    parser.add_argument(
        "--force", action="store_true", help="Explicitly regenerate all assets"
    )
    args = parser.parse_args()
    try:
        build(
            resume=args.resume,
            reject=args.reject,
            reason=args.reason,
            only=args.only,
            force=args.force,
        )
    except (RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"Sprite build stopped: {exc}", file=sys.stderr)
        sys.exit(1)
