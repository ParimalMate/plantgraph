"""Run the matcher on every tag in the database, and handle human reviews."""

from psycopg.types.json import Jsonb

from plantgraph.db import run_file
from plantgraph.matching import Asset, Matcher


def link_tags(run, config: dict) -> dict:
    """Match all tags again and save the outcome. Human decisions are never touched."""
    conn = run.conn
    with run.timed("match tags") as counts, conn.transaction():
        assets = [
            # The number is the last part of the asset id: 23-PT-92531A -> 92531A
            Asset(a["asset_id"], a["area"], a["type_code"], a["asset_id"].rsplit("-", 1)[-1])
            for a in conn.execute(
                """SELECT asset_id, area, type_code FROM model.assets
                   WHERE level IN ('equipment', 'instrument')
                     AND area IS NOT NULL AND type_code IS NOT NULL"""
            )
        ]
        matcher = Matcher(assets, config["matching"])
        conn.execute(
            """CREATE TEMP TABLE decisions (
                   source_system text, source_tag text, outcome text, reason text,
                   method text, asset_id text, confidence float8, candidates jsonb
               ) ON COMMIT DROP"""
        )
        tags = conn.execute(
            """SELECT * FROM model.tag_references AS t
               WHERE NOT EXISTS (
                   SELECT 1 FROM ops.match_review AS r
                   WHERE r.source_system = t.source_system AND r.source_tag = t.source_tag
                     AND r.status IN ('approved', 'rejected'))"""
        ).fetchall()
        with conn.cursor().copy("COPY decisions FROM STDIN") as copy:
            for tag in tags:
                decision = matcher.match(tag["source_tag"], tag["area_hint"], tag["type_code"])
                best = decision.candidates[0] if decision.candidates else None
                copy.write_row(
                    (
                        tag["source_system"],
                        tag["source_tag"],
                        decision.outcome,
                        decision.reason,
                        decision.method,
                        best.asset_id if best else None,
                        best.confidence if best else None,
                        Jsonb([vars(c) for c in decision.candidates]),
                    )
                )
        params = {"run_id": run.run_id}
        run_file(conn, "transform/save_links.sql", params)
        run_file(conn, "transform/save_reviews.sql", params)
        run_file(conn, "checks/orphan_tags.sql", params)
        outcomes = {
            row["outcome"]: row["n"]
            for row in conn.execute("SELECT outcome, count(*) AS n FROM decisions GROUP BY 1")
        }
        counts["received"], counts["new"] = len(tags), outcomes.get("link", 0)
    return outcomes


# --- Reviews --------------------------------------------------------------------


class ReviewError(Exception):
    """The requested review decision is not possible."""


def pending_reviews(conn, limit: int = 20) -> list[dict]:
    return conn.execute(
        """SELECT review_id, source_system, source_tag, reason, candidates
           FROM ops.match_review WHERE status = 'pending' ORDER BY review_id LIMIT %s""",
        (limit,),
    ).fetchall()


def approve(run, review_id: int, asset_id: str | None = None) -> str:
    """Link the tag to `asset_id`, or to the best candidate if none is given."""
    with run.conn.transaction():
        review = _lock_pending(run.conn, review_id)
        if asset_id is None:
            if not review["candidates"]:
                raise ReviewError(f"Review {review_id} has no candidates, name an asset")
            asset_id = review["candidates"][0]["asset_id"]
        known = run.conn.execute("SELECT 1 FROM model.assets WHERE asset_id = %s", (asset_id,))
        if known.fetchone() is None:
            raise ReviewError(f"Asset {asset_id} does not exist")
        run.conn.execute(
            """UPDATE ops.match_review
               SET status = 'approved', decided_asset_id = %s, decided_at = now()
               WHERE review_id = %s""",
            (asset_id, review_id),
        )
        run.conn.execute(
            """INSERT INTO model.relationships
                   (source_system, source_tag, asset_id, confidence, method, run_id)
               VALUES (%s, %s, %s, 1, 'review', %s)""",
            (review["source_system"], review["source_tag"], asset_id, run.run_id),
        )
    return asset_id


def reject(run, review_id: int) -> None:
    """Record that none of the candidates is right. The tag stays without an asset."""
    with run.conn.transaction():
        _lock_pending(run.conn, review_id)
        run.conn.execute(
            """UPDATE ops.match_review SET status = 'rejected', decided_at = now()
               WHERE review_id = %s""",
            (review_id,),
        )


def _lock_pending(conn, review_id: int) -> dict:
    review = conn.execute(
        "SELECT * FROM ops.match_review WHERE review_id = %s FOR UPDATE", (review_id,)
    ).fetchone()
    if review is None:
        raise ReviewError(f"Review {review_id} does not exist")
    if review["status"] != "pending":
        raise ReviewError(f"Review {review_id} was already {review['status']}")
    return review
