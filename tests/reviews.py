"""An agent that has read a review, and an author who agrees with it: for tests that need both."""

from __future__ import annotations

from leafgit.reviews_manager import ReviewsManager

KINDS = {
    "text": "text_edit",
    "figure": "figure_table",
    "experiment": "experiment_needed",
    "rebuttal": "rebuttal_only",
}


def triage(manager: ReviewsManager, review: str, *kinds: str) -> None:
    """Say of each comment, in order, how it is answered; the author agrees."""
    rows = manager.get_matrix(review)
    assert len(rows) == len(kinds)
    for row, kind in zip(rows, kinds, strict=True):
        manager.update_item(review, row["item_id"], action_type=KINDS[kind], severity="Minor")
    manager.approve(review)
