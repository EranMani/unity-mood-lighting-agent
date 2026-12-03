"""frame_metrics.py — pure pixel-level checks on a captured PNG, no Unity CLI
calls at all (PIL only). Split out of unity_bridge.py (2026-12-03) since
these never touch Unity; they analyze a screenshot already on disk.

Threshold calibration history (the camera-near-clip-plane recalibration,
the "percentile stats can't see a small salient highlight" finding) lives in
docs/unity-bridge-history.md.
"""

import json
from pydantic import BaseModel, Field

# --- Thresholds (see unity-bridge-history.md for calibration numbers) -----
VISIBILITY_MEAN_BRIGHTNESS_FLOOR = 1.0  # out of 255
VISIBILITY_NEAR_BLACK_PCT_CEILING = 99.0  # % of pixels below NEAR_BLACK_THRESHOLD
NEAR_BLACK_THRESHOLD = 15  # out of 255, per-pixel
CONTRAST_SPREAD_FLOOR = 3.0  # p90 - p10 luminance, out of 255
P10_CEILING = 30.0  # dark-zone luminance must actually be dark, out of 255


class FrameVisibility(BaseModel):
    """Whether a captured frame has any visible content left, or has been
    pushed past the point where there's anything to judge a mood against."""

    mean_brightness: float = Field(description="0-255, average luminance across the whole frame.")
    pct_near_black: float = Field(description="0-100, percentage of pixels below the near-black threshold.")
    visible: bool = Field(description="False if the frame is effectively blank/unreadable.")


def check_frame_visibility(image_path: str) -> FrameVisibility:
    """Pure pixel check, no LLM — catches the opposite failure from
    check_frame_contrast: pushed all the way to near-black/unreadable."""
    from PIL import Image

    img = Image.open(image_path).convert("L")
    histogram = img.histogram()
    total_pixels = img.width * img.height
    mean_brightness = sum(i * count for i, count in enumerate(histogram)) / total_pixels
    near_black_pixels = sum(histogram[: NEAR_BLACK_THRESHOLD + 1])
    pct_near_black = (near_black_pixels / total_pixels) * 100

    visible = (
        mean_brightness >= VISIBILITY_MEAN_BRIGHTNESS_FLOOR
        and pct_near_black <= VISIBILITY_NEAR_BLACK_PCT_CEILING
    )
    return FrameVisibility(
        mean_brightness=round(mean_brightness, 1),
        pct_near_black=round(pct_near_black, 1),
        visible=visible,
    )


def _frame_percentiles(image_path: str, percentiles: tuple[int, ...]) -> list[int]:
    """Shared pixel-histogram percentile helper, pure PIL (no numpy)."""
    from PIL import Image

    img = Image.open(image_path).convert("L")
    histogram = img.histogram()
    total_pixels = img.width * img.height

    def _percentile(pct: float) -> int:
        target = total_pixels * pct / 100
        cumulative = 0
        for luminance, count in enumerate(histogram):
            cumulative += count
            if cumulative >= target:
                return luminance
        return 255

    return [_percentile(p) for p in percentiles]


class ScenePalette(BaseModel):
    """Dominant colors actually present in the scene's own baseline render,
    extracted from real screenshot pixels (2026-11-30) rather than guessed,
    so the lighting agent can pick a key/fill/rim color native to the
    scene's real content."""

    dominant: tuple[float, float, float] = Field(description="The single most common real color in the scene (0-1 RGB). (0.5, 0.5, 0.5) if effectively monochrome.")
    secondary: tuple[float, float, float] | None = Field(default=None, description="The second most common distinct color cluster, or None if effectively monochrome.")
    accent: tuple[float, float, float] | None = Field(default=None, description="A third, less common color cluster, or None if fewer than 3 clusters were found.")


def extract_scene_palette(image_path: str, n_clusters: int = 3) -> ScenePalette:
    """No k-means/ML dependency needed for 3 buckets — downsamples, converts
    to HSV, drops near-grey/near-black/near-white pixels (shadow/highlight
    range, not real color identity), buckets the rest into 12 hue bins, and
    returns the n_clusters most populous bins as averaged RGB."""
    from PIL import Image
    import colorsys
    from collections import Counter

    img = Image.open(image_path).convert("RGB").resize((160, 90))
    buckets: Counter[int] = Counter()
    bucket_rgb_sum: dict[int, list[int]] = {}
    for r, g, b in img.getdata():  # type: ignore[misc]
        h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
        if s < 0.15 or v < 0.08 or v > 0.95:
            continue
        bucket = round(h * 11) % 12
        buckets[bucket] += 1
        acc = bucket_rgb_sum.setdefault(bucket, [0, 0, 0])
        acc[0] += r
        acc[1] += g
        acc[2] += b

    ranked = buckets.most_common(n_clusters)
    colors: list[tuple[float, float, float]] = [
        (
            round(bucket_rgb_sum[bucket][0] / count / 255, 3),
            round(bucket_rgb_sum[bucket][1] / count / 255, 3),
            round(bucket_rgb_sum[bucket][2] / count / 255, 3),
        )
        for bucket, count in ranked
    ]

    dominant = colors[0] if colors else (0.5, 0.5, 0.5)
    secondary = colors[1] if len(colors) > 1 else None
    accent = colors[2] if len(colors) > 2 else None
    return ScenePalette(dominant=dominant, secondary=secondary, accent=accent)


class FrameBrightness(BaseModel):
    """A scene's render brightness in real pixel terms — the lighting
    agent's calibration anchor for 'how bright is bright' in this scene's
    own units."""

    mean_brightness: float = Field(description="0-255, average luminance across the whole frame.")
    p90: float = Field(description="90th percentile luminance, 0-255 — how bright the frame's brightest 10% already gets.")


def measure_frame_brightness(image_path: str) -> FrameBrightness:
    """Pure pixel measurement, no LLM — same percentile machinery as
    check_frame_contrast, but a plain fact, not a pass/fail judgment."""
    from PIL import Image

    img = Image.open(image_path).convert("L")
    histogram = img.histogram()
    total_pixels = img.width * img.height
    weighted_sum = sum(luminance * count for luminance, count in enumerate(histogram))
    mean_brightness = weighted_sum / total_pixels

    p90 = _frame_percentiles(image_path, (90,))[0]
    return FrameBrightness(mean_brightness=round(mean_brightness, 1), p90=float(p90))


class FrameContrast(BaseModel):
    """Whether a captured frame has real brightness SPREAD (a genuinely
    bright zone and a genuinely dark zone), distinct from FrameVisibility
    (which only catches near-total-black)."""

    p10: float = Field(description="10th percentile luminance, 0-255 — how dark the dark zone actually gets.")
    p90: float = Field(description="90th percentile luminance, 0-255 — how bright the bright zone actually gets.")
    spread: float = Field(description="p90 - p10. Necessary but NOT sufficient alone — see has_real_contrast.")
    has_real_contrast: bool = Field(description="True only if spread>=CONTRAST_SPREAD_FLOOR AND p10<=P10_CEILING.")


def check_frame_contrast(image_path: str) -> FrameContrast:
    """Pure pixel check, no LLM. Only meaningful for moods that call for
    high contrast — callers gate this on mood_breakdown.requires_high_contrast."""
    p10, p90 = _frame_percentiles(image_path, (10, 90))
    spread = p90 - p10
    return FrameContrast(
        p10=float(p10),
        p90=float(p90),
        spread=float(spread),
        has_real_contrast=(spread >= CONTRAST_SPREAD_FLOOR) and (p10 <= P10_CEILING),
    )
