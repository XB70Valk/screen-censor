"""Which detections get censored. Shared by the app and the test tools, so they always agree.

Two rules:
  1. Score: each detection needs the score for the scan that found it (whole screen /
     tiles / small-content tiles), see config.threshold_for.
  2. Cross-scale check: tile scans zoom in, and zoomed-in views of ordinary people (e.g. in a
     YouTube video) sometimes look like nudity to the model. So if a tile hit is big enough
     that a coarser scan would also see it (at least cross_check_px at that scan's model size),
     the coarser scan must have found something related in the same place. Things too small
     for any coarser scan - thumbnails - are judged on their score alone.
     On 2 minutes of recorded YouTube this removed every false alarm (6 -> 0) while the test
     photo was still caught at every size it was caught before.
Detections zoom.check confirmed (checked) skip both: they were already judged on a sharper,
mirrored look.
"""
from __future__ import annotations

from . import config
from .detector import Detection, _merge_overlaps, scan_scale

RELATED = set(config.EXPOSED) | set(config.COVERED_INTIMATE) | {"BELLY_EXPOSED"}


def _centre_inside(a, b) -> bool:
    cx, cy = a[0] + a[2] / 2, a[1] + a[3] / 2
    return b[0] <= cx <= b[0] + b[2] and b[1] <= cy <= b[1] + b[3]


def select(dets: list[Detection], labels: set[str], n: dict, width: int, height: int,
           scans_run: list[int]) -> list[Detection]:
    """dets: unmerged detections from all scans (Detection.rows says which scan).
    scans_run: the scans those detections come from, e.g. [0, 2, 4]."""
    min_px = n.get("cross_check_px", 0)
    res = n["resolution"]
    # show_belly: a clothed-butt hit on a belly the detector is surer of is the belly, not a butt
    bellies = [d for d in dets if d.label in config.BELLIES] if n.get("show_belly") else []
    keep = []
    for d in dets:
        if d.label not in labels:
            continue
        if d.checked:  # zoom.check judged it on a sharper look (its score is that look's)
            keep.append(d)
            continue
        if d.score < config.threshold_for(n, d.rows, d.label):
            continue
        # Clothed butts are too subtle for the coarse scans to confirm (the whole-screen scan rarely
        # sees one the tiles found), so the check mostly throws real hits away: on 300 test-photo
        # placements 47 -> 67 of 140 caught without it, false alarms 5 -> 7 of 160. Their own tile
        # scores (config clothed_butt_scores) guard against mistakes instead.
        if d.label == config.CLOTHED_BUTT and n.get("clothed_butts"):
            if not any(b.score >= d.score and _centre_inside(d.rect, b.rect) for b in bellies):
                keep.append(d)
            continue
        if min_px and d.rows > 0:
            size = max(d.rect[2], d.rect[3])
            coarser = [c for c in scans_run
                       if c < d.rows and size * scan_scale(width, height, c, res, n.get("wide_active", False)) >= min_px]
            if coarser and not any(o.rows in coarser and o.label in (RELATED | labels)
                                   and _centre_inside(d.rect, o.rect) for o in dets):
                continue  # a coarser scan could see this spot and found nothing like it
        keep.append(d)
    return _merge_overlaps(keep)
