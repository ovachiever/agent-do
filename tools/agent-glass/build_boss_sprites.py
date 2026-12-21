#!/usr/bin/env python3
"""Generate Glass's eight boss assets with Nano Banana 3 and the native packer.

Raw generations, prompts and receipts stay under .dev/glass-sprites; only a
complete, validated asset set is published. No third-party image libraries.
"""

from datetime import datetime, timezone
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from glass_sprites import SPRITES_DIR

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


def prompt_for(key: str) -> str:
    if key == "arena-bg":
        return ARENA_PROMPT
    return (
        STYLE
        + SUBJECTS[key]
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
    media_call=None,
    run=subprocess.run,
) -> Path:
    if reject and (
        resume is None or reject not in {"arena-bg", *SUBJECTS} or not reason
    ):
        raise ValueError(
            "Visual rejection requires --resume, a known asset and --reason"
        )
    if media_call is None:
        sys.path.insert(0, str(ROOT / "lib"))
        from ai_router import media_call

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
            if current["assets"][key]["source_sha256"] in rejected_hashes:
                archive = work / (
                    "rejected-assets-"
                    + datetime.now(timezone.utc).strftime("%H%M%S.%f")
                )
                SPRITES_DIR.rename(archive)
                break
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
    for key in ["arena-bg", *SUBJECTS]:
        mode = (
            "arena"
            if key == "arena-bg"
            else "projectile"
            if key == "prism-slash"
            else "fighter"
        )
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
        "version": 1,
        "model": MODEL,
        "frame_width": 64,
        "frame_height": 64,
        "frame_count": 4,
        "bosses": BOSSES,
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
        f"Saved 8 sprites and manifest to {SPRITES_DIR}; receipts: {work}", flush=True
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
        choices=["arena-bg", *SUBJECTS],
        help="Reject a generated asset after visual review; consumes only remaining attempts",
    )
    parser.add_argument(
        "--reason", help="Visual defect and correction for the next generation"
    )
    args = parser.parse_args()
    try:
        build(resume=args.resume, reject=args.reject, reason=args.reason)
    except (RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"Sprite build stopped: {exc}", file=sys.stderr)
        sys.exit(1)
