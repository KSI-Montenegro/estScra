"""Checks that a released photo is usable on the website: big enough, not a phone screenshot or a
photo inside black bars, and not a copy of another photo of the same listing.

The checks are independent of watermark cleanup. They never change ready_for_listing in the
photo state; publishable() and mark_duplicates() decide what the published feed may count.
"""
import io

import numpy as np
from PIL import Image, ImageOps

POLICY = 'photo-quality-v1'
# GRADEN's minimum: 500 px on the long side and 320 px on the short side.
MIN_LONG, MIN_SHORT = 500, 320
# Phone screens are 19.5:9 or taller. Tall phone photos have that shape too, so the shape alone is not
# enough: a screenshot also has a black status or navigation band at an edge (SCREENSHOT_BAND of the side).
SCREENSHOT_RATIO, SCREENSHOT_BAND = 1.9, .02
# A border band is black and flat: mean luminance and spread below these values, so night skies and
# dark furniture, which are dark but textured, do not count.
BAR_MEAN, BAR_STD = 16, 6
# Hold the photo when black bands cover this share of the frame: the photo is a small part of the image.
BAR_SHARE = .25
# Two photos of one listing within this many differing bits of a 64-bit dHash are the same picture.
NEAR_DUPLICATE_BITS = 6


def base_sha(row):
    """The sha256 of the checked file: the cleaned edit when one is selected, otherwise the source copy."""
    if row.get('selected_version') == 'cleaned' and row.get('cleaned_url'):
        return row.get('repair_output_sha256')
    return row.get('optimized_sha256')


def upscaled(row):
    """An upscaled copy exists and was made from the row's current checked file (see upscale.py)."""
    return bool(row.get('upscaled_url') and row.get('upscaled_sha256') and base_sha(row)
                and row.get('upscaled_from_sha256') == base_sha(row))


def released_sha(row):
    """The sha256 of the file the feed releases for this row."""
    return row['upscaled_sha256'] if upscaled(row) else base_sha(row)


def released_url(row):
    """The URL the feed releases for this row."""
    return row['upscaled_url'] if upscaled(row) else row.get('active_url')


def dhash(gray):
    small = np.asarray(Image.fromarray(gray).resize((9, 8), Image.Resampling.LANCZOS), dtype=np.int16)
    bits = (small[:, 1:] > small[:, :-1]).flatten()
    return '%016x' % int(''.join('1' if b else '0' for b in bits), 2)


def bar_depth(lines):
    """How many lines from the start of `lines` (each a 1-D luminance array) are dark and flat."""
    depth = 0
    for line in lines:
        if line.mean() >= BAR_MEAN or line.std() >= BAR_STD:
            break
        depth += 1
    return depth


def black_bars(gray):
    """Black band depth at each edge as a share of that side (top, bottom, left, right), and the share
    of the frame the bands cover."""
    h, w = gray.shape
    top, bottom = bar_depth(gray), bar_depth(gray[::-1])
    left, right = bar_depth(gray.T), bar_depth(gray.T[::-1])
    if top + bottom >= h or left + right >= w:
        return [1., 1., 1., 1.], 1.
    sides = [round(top / h, 4), round(bottom / h, 4), round(left / w, 4), round(right / w, 4)]
    return sides, round(1 - ((h - top - bottom) * (w - left - right)) / (h * w), 4)


def analyze(data, digest):
    """Measure a released file. `digest` is its sha256, so a stale measurement can be recognised."""
    with Image.open(io.BytesIO(data)) as image:
        image = ImageOps.exif_transpose(image)
        width, height = image.size
        gray = np.asarray(image.convert('L'))
    scale = max(1, max(gray.shape) // 400)
    sides, share = black_bars(gray[::scale, ::scale])
    return {'policy': POLICY, 'sha256': digest, 'width': width, 'height': height,
            'dhash': dhash(gray), 'black_bar_sides': sides, 'black_bar_share': share}


def measured(row):
    q = row.get('photo_quality') or {}
    return q if q.get('policy') == POLICY and q.get('sha256') and q.get('sha256') == released_sha(row) else {}


def issues(row):
    """Reasons the released file is unusable, from its measurement or, before that, its recorded size."""
    q = measured(row)
    size = (q.get('width'), q.get('height')) if q else tuple(
        (row.get('upscaled_dimensions') if upscaled(row) else row.get('dimensions')) or ())
    found = []
    if len(size) == 2 and all(size):
        long_side, short_side = max(size), min(size)
        if long_side < MIN_LONG or short_side < MIN_SHORT:
            found.append('below_minimum_size')
        if q and size[1] / size[0] >= SCREENSHOT_RATIO and max(q.get('black_bar_sides') or [0]) >= SCREENSHOT_BAND:
            found.append('phone_screenshot')
    if q and q.get('black_bar_share', 0) >= BAR_SHARE:
        found.append('black_bars')
    return found


def hamming(a, b):
    return bin(int(a, 16) ^ int(b, 16)).count('1')


def mark_duplicates(rows, eligible):
    """Set duplicate_of on every eligible row that repeats an earlier eligible row of the same listing.

    An exact copy has the same original bytes; a near copy has a dHash within NEAR_DUPLICATE_BITS.
    The lowest-numbered photo is kept. Rows that are not eligible are never kept and never marked.
    """
    kept = []
    for row in sorted(rows, key=lambda r: int(r.get('image_number') or 0)):  # stable for rows without one
        row.pop('duplicate_of', None)
        if not eligible(row):
            continue
        q = measured(row)
        for first in kept:
            fq = measured(first)
            if ((row.get('source_sha256') and row.get('source_sha256') == first.get('source_sha256'))
                    or (q and fq and hamming(q['dhash'], fq['dhash']) <= NEAR_DUPLICATE_BITS)):
                row['duplicate_of'] = int(first.get('image_number') or 0)
                break
        else:
            kept.append(row)
