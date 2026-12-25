"""Score entity matching against the labeled tag pairs.

Definitions
-----------
Precision: correct automatic links / all automatic links.
Recall:    correct automatic links / all tags that have a true asset.
           A tag that waits in the review queue counts as missed.
"""

from collections import Counter, defaultdict


def score_matching(pairs: list[dict], links: dict, reviews: set) -> dict:
    """links: {(system, tag): asset_id} made automatically; reviews: {(system, tag)}"""
    correct = wrong = 0
    by_style = defaultdict(Counter)
    for pair in pairs:
        key = (pair["source_system"], pair["source_tag"])
        linked_to = links.get(key)
        if linked_to:
            result = "correct" if linked_to == pair["true_asset"] else "wrong"
        elif key in reviews:
            result = "review"
        else:
            result = "orphan"
        correct += result == "correct"
        wrong += result == "wrong"
        by_style[pair["style"]][result] += 1
    with_asset = sum(1 for pair in pairs if pair["true_asset"])
    return {
        "labeled_pairs": len(pairs),
        "pairs_with_asset": with_asset,
        "linked": correct + wrong,
        "linked_correctly": correct,
        "precision": correct / (correct + wrong) if correct + wrong else None,
        "recall": correct / with_asset if with_asset else None,
        "review_queue": len(reviews),
        "by_tag_format": {style: dict(counts) for style, counts in sorted(by_style.items())},
    }


def read_links(conn) -> tuple[dict, set]:
    links = {
        (row["source_system"], row["source_tag"]): row["asset_id"]
        for row in conn.execute("SELECT * FROM model.relationships WHERE method <> 'review'")
    }
    reviews = {
        (row["source_system"], row["source_tag"])
        for row in conn.execute("SELECT * FROM ops.match_review WHERE status = 'pending'")
    }
    return links, reviews
