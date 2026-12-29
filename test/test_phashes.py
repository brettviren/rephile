from pathlib import Path

import pytest
from click.testing import CliRunner
from sqlalchemy.exc import IntegrityError

from rephile import Rephile, attrs, digest, files, paths, phashes
from rephile.__main__ import cli
from rephile.dbtypes import Digest, Phash


images = Path(__file__).resolve().parents[1] / "images"
viren, copy, moon = [str(images / name) for name in
                     ("viren.jpg", "viren2.jpg", "moon.jpg")]


@pytest.fixture
def rep():
    app = Rephile("sqlite://")
    with app.session:
        yield app


def test_model(rep):
    dig = Digest(id="one")
    row = Phash(kind="per", value="0" * 16)
    dig.phashes.append(row)
    rep.session.add(dig)
    rep.session.commit()
    assert row.digest is dig
    assert dig.find_phash("perceptual") is dig.find_phash("PER") is row
    assert dig.find_phash("average") is None
    with pytest.raises(ValueError, match="Unknown hash kind"):
        dig.find_phash("peroxide")
    dig.phashes.append(Phash(kind="per", value="1" * 16))
    with pytest.raises(IntegrityError):
        rep.session.flush()
    rep.session.rollback()


def test_ingest(rep, monkeypatch, tmp_path):
    monkeypatch.setattr(digest, "pmapgroup", lambda fn, items, n: fn(items))
    monkeypatch.setattr(files, "mime_one", lambda path: "image/jpeg")
    monkeypatch.setattr(files, "magic_one", lambda path: "JPEG")
    monkeypatch.setattr(attrs, "exif", lambda items: [{} for path in items])
    other = tmp_path / "other.txt"
    other.write_text("not an image")
    first, second, third, text = rep.digest([viren, copy, moon, other])
    assert first is second
    assert len(first.paths) == 2
    assert not text.phashes
    assert len(third.phashes) == 6
    assert {r.kind: r.value for r in first.phashes} == {
        k: str(v) for k, v in files.phash_all(viren).items()}
    assert rep.digest([viren]) == [first]
    assert rep.session.query(Phash).count() == 12
    assert rep.like_image(copy, threshold=0) == [(0, first)]


def test_backfill(rep, tmp_path):
    ses = rep.session
    other = tmp_path / "text"
    other.write_text("no image")
    fallback = paths.make_one(copy, "fallback")
    fallback.id = str(tmp_path / "old")
    lost = paths.make_one(moon, "lost")
    lost.id = lost.real = str(tmp_path / "missing")
    for p in [fallback, lost, paths.make_one(other, "text")]:
        ses.add(Digest(id=p.digest_id, paths=[p]))
    ses.add(Digest(id="empty"))
    ses.commit()
    Phash.__table__.drop(ses.get_bind())
    assert rep.backfill_phashes("perceptual") == 1
    row = ses.query(Phash).one()
    old_id = row.id
    row.value = "0" * 16
    ses.commit()
    assert rep.backfill_phashes() == 5
    assert rep.backfill_phashes() == 0
    assert row.value == "0" * 16
    assert rep.backfill_phashes("per", force=True) == 1
    assert row.id == old_id
    assert row.value == str(files.phash(copy, "per"))
    assert ses.query(Phash).count() == 6
    assert phashes.make_some([(lost.id, "lost"), (other, "text")]) == []


@pytest.mark.parametrize("name", phashes.KINDS)
def test_similarity(rep, name):
    kind = name[:3]
    original = files.phash(viren, kind)
    other = files.phash(moon, kind)
    restored = phashes.parse_hash(str(original), name)
    assert str(restored) == str(original)
    assert phashes.distance(original, restored, kind) == 0
    gap = original - other
    assert gap > 0
    assert phashes.distance(str(original), str(other), name) == gap
    assert phashes.distance(str(other), original, kind) == other - original

    ses = rep.session
    for did in ("b", "a", "c"):
        ses.add(Digest(id=did))
    ses.add_all(phashes.make([(viren, "b"), (copy, "a"), (moon, "c")],
                             kinds=[name, kind]))
    ses.commit()
    a, b, c = [ses.get(Digest, did) for did in "abc"]
    exact = [(0, a), (0, b)]
    assert rep.like_image(viren, name, 0) == exact
    assert rep.like_image(a, kind, 0) == exact
    assert rep.like_hash(original, name, 0) == exact
    assert rep.like_hash(str(original), kind, gap) == exact + [(gap, c)]


def test_parallel_make():
    rows = phashes.make([(viren, "first"), (moon, "second")],
                        nproc=2, kinds="average")
    assert [(r.digest_id, r.kind) for r in rows] == [
        ("first", "ave"), ("second", "ave")]


def test_crop_fraction(rep):
    original = "0000000000000000"
    changed = "0000000000000001"
    gap = phashes.distance(original, changed, "cro")
    assert 0 < gap < 1
    dig = Digest(id="one", phashes=[Phash(kind="cro", value=changed)])
    rep.session.add(dig)
    assert rep.like_hash(original, "cro", 0) == []
    assert rep.like_hash(original, "cro", gap) == [(gap, dig)]


def test_cli(tmp_path):
    cache = str(tmp_path / "cache.db")
    with Rephile(cache).session as ses:
        ses.add(Digest(id="one", paths=[paths.make_one(viren, "one")]))
        ses.commit()

    def run(*args):
        result = CliRunner().invoke(cli, ["-c", cache, *args])
        assert result.exit_code == 0, result.exception
        return result.output.strip()

    value = str(files.phash(viren, "per"))
    assert run("phash", viren) == f"{viren} per {value}"
    assert len(run("phash", "-k", "all", viren).splitlines()) == 6
    assert run("phash-backfill") == "6 hashes written"
    assert run("phash-backfill", "-k", "per") == "0 hashes written"
    assert run("phash-backfill", "-F", "-k", "per") == "1 hashes written"
    assert run("like-image", copy) == f"0 one {viren}"
    assert run("like-hash", "-k", "per", "-t", "0", value) == f"0 one {viren}"
    assert run("like-image", "-t", "0", moon) == ""
    with Rephile(cache).session as ses:
        dig = ses.get(Digest, "one")
        dig.paths.clear()
        ses.commit()
    assert run("like-hash", value) == "0 one"
    bad = CliRunner().invoke(cli, ["-c", cache, "like-hash", "nope"])
    assert bad.exit_code != 0
    assert "Invalid per hash" in bad.output
