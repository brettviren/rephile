#!/usr/bin/env python3
'''Store and compare perceptual hashes.'''
import os
import re
from functools import partial
from multiprocessing import Pool

import imagehash
from PIL import Image
from sqlalchemy.orm import selectinload

from rephile import files
from rephile.dbtypes import Digest, Phash
from rephile.util import chunkify, flatten


KINDS = ("average", "perceptual", "difference", "wavelet", "color", "crop-resistant")
IMAGE_ERRORS = (OSError, Image.DecompressionBombError, SyntaxError, ValueError)


def normalize_kind(kind):
    name = kind.strip().lower() if isinstance(kind, str) else ""
    if name in KINDS or name in files.phashers:
        return name[:3]
    raise ValueError(f"Unknown hash kind {kind!r}, expected one of {', '.join(KINDS)}")


def _kinds(kinds):
    if kinds is None or kinds == "all":
        return tuple(files.phashers)
    if isinstance(kinds, str):
        kinds = [kinds]
    return tuple(dict.fromkeys(normalize_kind(k) for k in kinds))


def make_some(pis, kinds=None):
    'Compute selected hashes with one image open per (path, digest ID).'
    kinds = _kinds(kinds)
    rows = []
    for path, did in pis:
        try:
            with Image.open(path) as img:
                for kind in kinds:
                    value = files.phashers[kind](img)
                    rows.append(Phash(digest_id=did, kind=kind, value=str(value)))
        except IMAGE_ERRORS:
            continue
    return rows


def make(pis, nproc=1, kinds=None):
    if nproc == 1:
        return make_some(pis, kinds)
    pis = list(pis)
    if not pis:
        return []
    worker = partial(make_some, kinds=_kinds(kinds))
    with Pool(processes=nproc) as pool:
        return flatten(pool.map(worker, chunkify(pis, nproc)))


def _from_paths(dig, kinds):
    for p in dig.paths:
        for path in (p.id, p.real):
            if path and os.path.isfile(path):
                rows = make_some([(path, dig.id)], kinds)
                if rows:
                    return rows
    return []


def backfill(session, kinds=None, force=False):
    'Return the number of hashes inserted or recomputed.'
    kinds = _kinds(kinds)
    Phash.__table__.create(session.connection(), checkfirst=True)
    digs = session.query(Digest).options(selectinload(Digest.paths),
                                         selectinload(Digest.phashes))
    count = 0
    for dig in digs.yield_per(200):
        existing = {row.kind: row for row in dig.phashes}
        needed = [k for k in kinds if force or k not in existing]
        if not needed:
            continue
        for row in _from_paths(dig, needed):
            if row.kind in existing:
                existing[row.kind].value = row.value
            else:
                dig.phashes.append(row)
            count += 1
    session.commit()
    return count


def parse_hash(value, kind):
    'Decode hashes produced by the default ImageHash algorithms.'
    kind = normalize_kind(kind)
    if kind == "cro":
        if isinstance(value, imagehash.ImageMultiHash):
            return value
        pattern = r"[0-9a-fA-F]{16}(,[0-9a-fA-F]{16})*"
    else:
        if isinstance(value, imagehash.ImageHash):
            return value
        pattern = r"[0-3][0-9a-fA-F]{10}" if kind == "col" else r"[0-9a-fA-F]{16}"
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError(f"Invalid {kind} hash: {value!r}")
    if kind == "cro":
        return imagehash.hex_to_multihash(value)
    if kind == "col":
        # 14 bins of 3 bits. ImageHash subtraction compares flattened bits.
        return imagehash.hex_to_flathash(value, 3)
    return imagehash.hex_to_hash(value)


def distance(h1, h2, kind):
    'Crop-resistant distance is directional and may be fractional.'
    return parse_hash(h1, kind) - parse_hash(h2, kind)


def like_hash(session, target_hash, kind="perceptual", threshold=10):
    kind = normalize_kind(kind)
    target = parse_hash(target_hash, kind)
    rows = session.query(Digest, Phash.value).join(Digest.phashes).filter(
        Phash.kind == kind)
    matches = []
    for dig, value in rows.yield_per(500):
        dist = distance(target, value, kind)
        if dist <= threshold:
            matches.append((dist, dig))
    return sorted(matches, key=lambda pair: (pair[0], pair[1].id))


def like_image(session, path, kind="perceptual", threshold=10):
    kind = normalize_kind(kind)
    if isinstance(path, Digest):
        row = path.find_phash(kind)
        if row is None:
            rows = _from_paths(path, [kind])
            if not rows:
                raise ValueError(f"No hash or readable image for {path.id}")
            row = rows[0]
        target = row.value
    else:
        target = files.phash(path, kind)
    return like_hash(session, target, kind, threshold)
