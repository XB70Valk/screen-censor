"""Zoom-in re-check and mirror check of detections.

The whole-screen scan sees a 1920-pixel-wide monitor squeezed into 640 pixels, so a small part of
the picture is judged from about a third of its real detail: its box is rough, and its score
uncertain. Here each candidate is looked at again on a full-resolution crop around it (the model
then sees it up to 3x sharper), and - unless it was already a sure thing - on the same crop
mirrored left-to-right. A mistake rarely survives both views; a real find does.

  * Sure finds (score >= STRONG) are censored straight away (settled: worker posts them before this
    runs); the zoomed look only fits their box tighter. They are never dropped.
  * Borderline finds, down to LOOSE x the usual score, are kept only if the zoomed views agree:
    the mean of the two zoomed scores (a view that misses it counts 0) must reach the usual score.
    So a detection below the usual score can be caught (more found) and one above it that the
    zoomed views don't back up is dropped (fewer false alarms).
  * The refined box is the zoomed views' boxes averaged: tight, and steady from scan to scan.
  * More of the same part that both zoomed views find but the screen-wide scan missed (a second
    breast next to the first, say) is added too, if it reaches the usual score. A different part
    turning up only in the zoomed crop is not: on the offline scoreboard those were made up.
  * A find that was already big in its own scan (BIG_PX) has nothing to gain from a sharper look,
    and its crop loses the rest of the body around it: if it reaches the usual score it's settled
    too. Dropping those lost real finds, on the offline scoreboard and in full-screen video.

Each zoomed look is one model run (~3.5 ms for HotScreen y11s on an RTX 3060), nearest-to-deciding
first; candidates close together share one crop. After FREE_RUNS of them a scan gives up the rest
(judged unzoomed) as soon as `hurry` says something new on the screen is waiting to be scanned.
"""
from __future__ import annotations

from dataclasses import replace

import numpy as np

from .detector import Detection

STRONG = 0.6     # a sure thing: censored at once, only its box refined
LOOSE = 0.6      # borderline candidates start at this share of the usual score
CONTEXT = 2.0    # crop = the box plus twice its size on every side (5x its size; scoreboard: best)
MIN_CROP = 128   # px: never look at less than this (too little to recognise anything)
FREE_RUNS = 6    # zoomed model runs a scan always gets; the rest only while nothing else waits
MAX_RUNS = 40    # and never more than this
MATCH_IOU = 0.2  # a zoomed box this similar (or with its centre inside) is the same find
BIG_PX = 32      # a find at least this large in its scan's own (shrunk) picture can't be overruled
ADD_NEW = True   # add more of a candidate's part that both zoomed views find (see above)


def _iou(a, b) -> float:
    ix = max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union > 0 else 0.0


def _same(a, b) -> bool:
    cx, cy = a[0] + a[2] / 2, a[1] + a[3] / 2
    return _iou(a, b) >= MATCH_IOU or (b[0] <= cx <= b[0] + b[2] and b[1] <= cy <= b[1] + b[3])


def _crop_for(rect, width: int, height: int) -> tuple[int, int, int, int]:
    """Square crop (x0, y0, x1, y1) around a box, with context, inside the frame."""
    x, y, w, h = rect
    side = max(MIN_CROP, int(max(w, h) * (1 + 2 * CONTEXT)))
    side = min(side, width, height)
    cx, cy = x + w / 2, y + h / 2
    x0 = int(min(max(0, cx - side / 2), width - side))
    y0 = int(min(max(0, cy - side / 2), height - side))
    return x0, y0, x0 + side, y0 + side


def _inside(rect, crop, margin: float = 0.1) -> bool:
    """The box fits in the crop with some room around it (else it needs its own crop)."""
    x, y, w, h = rect
    x0, y0, x1, y1 = crop
    m = (x1 - x0) * margin
    return x >= x0 + m and y >= y0 + m and x + w <= x1 - m and y + h <= y1 - m


def settled(d: Detection, need, seen=None) -> bool:
    """Whether the zoomed views can't drop this find whatever they see: censor it at once."""
    return d.score >= STRONG or (d.score >= need(d) and seen is not None
                                 and max(d.rect[2], d.rect[3]) * seen(d.rows) >= BIG_PX)


def check(detector, frame: np.ndarray, dets: list[Detection], labels: set[str], need, seen=None,
          urgent=True, hurry=None, progress=None, ease=None) -> tuple[list[Detection], dict]:
    """dets: one scan's detections (unmerged, as decide.select takes them). labels: what gets
    censored. need(det) -> the score that detection needs (config.threshold_for).
    seen(rows) -> how much the scan that found a detection shrank the screen (detector.scan_scale);
    None: no find counts as big. urgent: rank in the card's queue (detector.GpuQueue).
    hurry() -> whether something is waiting for this scan to finish. progress(list): called with
    the checked finds so far, each time there are more. ease() -> the rank for the looks after the
    first FREE_RUNS, called once when it gets there.
    Returns (dets with the censorable candidates replaced by checked ones, stats)."""
    height, width = frame.shape[:2]
    stats = {"runs": 0, "checked": 0, "dropped": 0, "added": 0, "kept_sure": 0}
    cands = [d for d in dets if d.label in labels and d.score >= need(d) * LOOSE]
    if not cands:
        return dets, stats
    others = [d for d in dets if d not in cands]
    # the ones not censored yet first: those that reach the usual score, then the doubtful ones, the
    # surest first. The settled ones are on the screen already and only get a better fitting box
    cands.sort(key=lambda d: (settled(d, need, seen), d.score < need(d), -d.score))

    # crops: candidates close together share one; a sure find only needs the straight view
    crops: list[dict] = []
    for d in cands:
        home = next((c for c in crops if _inside(d.rect, c["box"])), None)
        if home is None:
            home = {"box": _crop_for(d.rect, width, height), "members": [], "mirror": False}
            crops.append(home)
        home["members"].append(d)
        home["mirror"] |= d.score < STRONG
    runs, plan = 0, []
    for c in crops:
        cost = 2 if c["mirror"] else 1
        if runs + cost > MAX_RUNS:
            if c["mirror"] and runs + 1 <= MAX_RUNS and all(m.score >= STRONG for m in c["members"]):
                c["mirror"], cost = False, 1
            else:
                c["skip"] = True
                continue
        runs += cost
        plan.append(c)

    out = list(others)

    def judge(c: dict) -> None:
        """Decide the finds of one crop, its views being in."""
        before = len(out)
        _judge(c, out, labels, need, seen, stats)
        if progress is not None and len(out) > before:
            progress(out[len(others):])

    images, owners = [], []
    chunk = detector.fixed_batch or 1  # what one run takes anyway
    results: list = []
    judged = 0

    def take_in() -> None:
        """The results so far, given to their crops; crops with all their views are judged."""
        nonlocal judged
        while judged < len(results):
            c, _ = owners[judged]
            views = 2 if c["mirror"] else 1
            if judged + views > len(results):
                return
            x0, y0, x1, y1 = c["box"]
            for (_, mirrored), found in zip(owners[judged:judged + views], results[judged:judged + views]):
                boxes = []
                for f in found:
                    fx, fy, fw, fh = f.rect
                    if mirrored:
                        fx = x1 - x0 - fx - fw
                    boxes.append(Detection(f.label, f.score, (fx + x0, fy + y0, fw, fh), 0))
                c["mirrored" if mirrored else "straight"] = boxes
            judged += views
            judge(c)

    for k, c in enumerate(plan):
        if len(images) >= FREE_RUNS and hurry is not None and hurry():
            for left in plan[k:]:
                left["skip"] = True
            break
        x0, y0, x1, y1 = c["box"]
        crop = np.ascontiguousarray(frame[y0:y1, x0:x1])
        images.append(crop)
        owners.append((c, False))
        if c["mirror"]:
            images.append(np.ascontiguousarray(crop[:, ::-1]))
            owners.append((c, True))
        while len(images) - len(results) >= chunk:
            if ease is not None and len(results) >= FREE_RUNS:
                urgent, ease = ease(), None
            results += detector.detect_images(images[len(results):len(results) + chunk], urgent)
            take_in()
    if len(results) < len(images):
        results += detector.detect_images(images[len(results):], urgent)
        take_in()
    stats["runs"] = len(images)
    for c in crops:
        if c.get("skip"):  # not looked at: judged by its own scan
            out += c["members"]
    return out, stats


def _judge(c: dict, out: list[Detection], labels: set[str], need, seen, stats: dict) -> None:
    """Add the finds of one crop that its zoomed views leave standing to `out`."""
    straight, mirrored = c.get("straight", []), c.get("mirrored")
    used = set()
    for d in c["members"]:
        s = _best(straight, d, used)
        m = _best(mirrored, d, used) if mirrored is not None else None
        views = [v for v in (s, m) if v is not None]
        if mirrored is not None:
            zscore = ((s.score if s else 0.0) + (m.score if m else 0.0)) / 2
        else:
            zscore = s.score if s else 0.0
        rect = _average([v.rect for v in views]) if views else d.rect
        if d.score >= STRONG:
            out.append(replace(d, rect=rect, checked=True))
            stats["kept_sure"] += 1
        elif settled(d, need, seen):
            out.append(replace(d, score=max(d.score, zscore), rect=rect, checked=True))
            stats["kept_sure"] += 1
        elif zscore >= need(d):
            out.append(replace(d, score=zscore, rect=rect, checked=True))
            stats["checked"] += 1
        else:
            stats["dropped"] += 1
    # parts both views found that the scan missed
    if mirrored is not None and ADD_NEW:
        kinds = {d.label for d in c["members"]}
        for s in straight:
            # only more of what was being checked (a second breast, say): a different part
            # turning up in a zoomed crop was a made-up find on the offline scoreboard
            if id(s) in used or s.label not in labels or s.label not in kinds:
                continue
            m = next((v for v in mirrored if id(v) not in used and v.label == s.label
                      and _same(s.rect, v.rect)), None)
            if m is None:
                continue
            zscore = (s.score + m.score) / 2
            probe = Detection(s.label, zscore, s.rect, c["members"][0].rows)
            if zscore >= need(probe) and not any(_same(s.rect, o.rect) for o in out if o.label == s.label):
                used |= {id(s), id(m)}
                out.append(replace(probe, rect=_average([s.rect, m.rect]), checked=True))
                stats["added"] += 1


def _best(views, d: Detection, used: set):
    """The zoomed view's box that is this detection (same label, same place), best score first."""
    if views is None:
        return None
    best = None
    for v in views:
        if id(v) in used or v.label != d.label or not _same(d.rect, v.rect):
            continue
        if best is None or v.score > best.score:
            best = v
    if best is not None:
        used.add(id(best))
    return best


def _average(rects) -> tuple[int, int, int, int]:
    a = np.array(rects, np.float32)
    x0, y0 = a[:, 0].mean(), a[:, 1].mean()
    x1, y1 = (a[:, 0] + a[:, 2]).mean(), (a[:, 1] + a[:, 3]).mean()
    return int(round(x0)), int(round(y0)), int(round(x1 - x0)), int(round(y1 - y0))
