"""Links, reviews and orphans in the database. Human decisions must survive."""

import shutil

import pytest

from plantgraph.build import build_model
from plantgraph.db import start_run
from plantgraph.linking import ReviewError, approve, pending_reviews, reject
from tests.helpers import bulk, one, snapshot

pytestmark = pytest.mark.integration


@pytest.fixture
def loaded(db_url, small_data, config):
    bulk(db_url, small_data[0], config)
    return db_url


def rebuild(url, config):
    with start_run(url, "rebuild") as run:
        build_model(run, config)


def outcomes(conn):
    """{(system, tag): how many places it appears in}: must be exactly one each."""
    return conn.execute(
        """SELECT t.source_system, t.source_tag,
                  (SELECT count(*) FROM model.relationships AS r
                   WHERE (r.source_system, r.source_tag) = (t.source_system, t.source_tag))
                + (SELECT count(*) FROM ops.match_review AS m WHERE m.status = 'pending'
                   AND (m.source_system, m.source_tag) = (t.source_system, t.source_tag))
                + (SELECT count(*) FROM ops.incidents AS i
                   WHERE i.check_name = 'orphan_tags' AND i.status = 'open'
                   AND (i.source, i.subject) = (t.source_system, t.source_tag)) AS places
           FROM model.tag_references AS t"""
    ).fetchall()


def test_every_tag_is_linked_or_in_review_or_an_orphan(loaded, conn):
    result = outcomes(conn)
    assert len(result) > 20
    assert [r for r in result if r["places"] != 1] == []


def test_links_have_enough_confidence_and_reviews_have_candidates(loaded, conn, config):
    assert one(conn, "SELECT min(confidence) FROM model.relationships") >= 0.8
    reviews = pending_reviews(conn)
    assert reviews
    for review in reviews:
        assert 1 <= len(review["candidates"]) <= 3
        assert review["reason"]


def test_approved_review_becomes_a_link_and_survives_later_runs(loaded, conn, config):
    review = pending_reviews(conn)[0]
    with start_run(loaded, "review") as run:
        chosen = approve(run, review["review_id"])
    assert chosen == review["candidates"][0]["asset_id"]
    for _ in range(2):
        link = conn.execute(
            "SELECT * FROM model.relationships WHERE source_system = %s AND source_tag = %s",
            (review["source_system"], review["source_tag"]),
        ).fetchone()
        assert (link["asset_id"], link["method"]) == (chosen, "review")
        rebuild(loaded, config)
    assert review["review_id"] not in [r["review_id"] for r in pending_reviews(conn)]


def test_reviewer_can_choose_an_asset_the_matcher_did_not_suggest(loaded, conn, config):
    review = pending_reviews(conn)[0]
    suggested = {c["asset_id"] for c in review["candidates"]}
    other = next(
        r["asset_id"]
        for r in conn.execute("SELECT asset_id FROM model.assets WHERE level = 'instrument'")
        if r["asset_id"] not in suggested
    )
    with start_run(loaded, "review") as run:
        approve(run, review["review_id"], other)
    rebuild(loaded, config)
    assert one(conn, "SELECT asset_id FROM model.relationships WHERE method = 'review'") == other


def test_rejected_review_stays_rejected_and_is_never_linked(loaded, conn, config):
    review = pending_reviews(conn)[0]
    with start_run(loaded, "review") as run:
        reject(run, review["review_id"])
    # Even if the matcher would now accept anything, the person's "no" counts.
    config["matching"].update(link_from=0.0, orphan_below=0.0, tie_margin=0.0)
    rebuild(loaded, config)
    status = one(
        conn, "SELECT status FROM ops.match_review WHERE review_id = %s", review["review_id"]
    )
    assert status == "rejected"
    linked = one(
        conn,
        "SELECT count(*) FROM model.relationships WHERE source_system = %s AND source_tag = %s",
        review["source_system"],
        review["source_tag"],
    )
    assert linked == 0


def test_decisions_survive_a_complete_replay(loaded, conn, small_data, config):
    first, second = pending_reviews(conn)[:2]
    with start_run(loaded, "review") as run:
        approve(run, first["review_id"])
        reject(run, second["review_id"])
    before = snapshot(conn)
    bulk(loaded, small_data[0], config)
    assert snapshot(conn) == before


def test_impossible_decisions_are_refused(loaded, conn):
    review_id = pending_reviews(conn)[0]["review_id"]
    with pytest.raises(ReviewError, match="does not exist"), start_run(loaded, "r") as run:
        approve(run, 999_999)
    with pytest.raises(ReviewError, match="NO-SUCH"), start_run(loaded, "r") as run:
        approve(run, review_id, "NO-SUCH-ASSET")
    with start_run(loaded, "r") as run:
        approve(run, review_id)
    with pytest.raises(ReviewError, match="already approved"), start_run(loaded, "r") as run:
        reject(run, review_id)


def test_orphan_is_resolved_when_its_asset_is_registered(
    db_url, conn, small_data, tmp_path, config
):
    folder = tmp_path / "source"
    shutil.copytree(small_data[0], folder)
    bulk(db_url, folder, config)
    orphan = conn.execute(
        """SELECT i.source, i.subject, t.area_hint FROM ops.incidents AS i
           JOIN model.tag_references AS t ON (t.source_system, t.source_tag) = (i.source, i.subject)
           WHERE i.check_name = 'orphan_tags' ORDER BY incident_id"""
    ).fetchone()
    from plantgraph.matching import clean_tag

    tag = clean_tag(orphan["subject"], config["matching"]["suffixes"])
    area = tag.area or orphan["area_hint"] or "21"
    parent = one(conn, "SELECT min(asset_id) FROM model.assets WHERE level = 'equipment'")
    new_asset = f"{area}-{tag.kind}-{tag.number}"
    with (folder / "functional_locations.csv").open("a") as file:
        file.write(f"{new_asset},{parent},INSTRUMENT,{tag.kind},{area},added later\n")
    bulk(db_url, folder, config)
    status = one(
        conn,
        "SELECT status FROM ops.incidents WHERE check_name = 'orphan_tags' AND subject = %s",
        orphan["subject"],
    )
    assert status == "resolved"
    linked_to = one(
        conn,
        "SELECT asset_id FROM model.relationships WHERE source_system = %s AND source_tag = %s",
        orphan["source"],
        orphan["subject"],
    )
    assert linked_to == new_asset


def test_orphan_readings_are_kept(loaded, conn):
    """An orphan tag has no asset, but its readings are not thrown away."""
    rows = one(
        conn,
        """SELECT count(*) FROM model.datapoints AS d
           JOIN model.timeseries AS t USING (timeseries_id)
           JOIN ops.incidents AS i ON i.subject = t.source_tag AND i.source = 'historian'
           WHERE i.check_name = 'orphan_tags'""",
    )
    assert rows > 0
