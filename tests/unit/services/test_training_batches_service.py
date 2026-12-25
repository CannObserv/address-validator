"""Tests for the training_batches service: state machine + CRUD helpers."""

from __future__ import annotations

import re

import pytest

from address_validator.services.training_batches import (
    ALLOWED_TRANSITIONS,
    InvalidTransitionError,
    assert_transition_allowed,
    create_batch,
    slug_problem,
)


def test_planned_to_active_allowed() -> None:
    assert_transition_allowed("planned", "active")


def test_active_to_deployed_allowed() -> None:
    assert_transition_allowed("active", "deployed")


def test_planned_to_deployed_rejected() -> None:
    with pytest.raises(InvalidTransitionError):
        assert_transition_allowed("planned", "deployed")


def test_closed_is_terminal_from_anywhere() -> None:
    for src in ("planned", "active", "deployed", "observing"):
        assert_transition_allowed(src, "closed")


def test_closed_has_no_outgoing_transitions() -> None:
    assert "closed" not in ALLOWED_TRANSITIONS or not ALLOWED_TRANSITIONS["closed"]


def test_identity_transition_rejected() -> None:
    with pytest.raises(InvalidTransitionError):
        assert_transition_allowed("active", "active")


@pytest.mark.parametrize("slug", ["multi-unit", "2026_03_28-multi_unit", "v1.2", "two words", "é"])
def test_slug_that_can_be_opened(slug: str) -> None:
    assert slug_problem(slug) is None


@pytest.mark.parametrize("slug", ["", "  ", ".", "..", "a/b", "a\\b", "a?b", "a#b", "50%"])
async def test_slug_that_cannot_be_opened_is_never_saved(slug: str) -> None:
    """The script that creates batches is held to the same rule as the form (#509)."""
    problem = slug_problem(slug)
    assert problem
    with pytest.raises(ValueError, match=re.escape(problem)):
        await create_batch(None, slug=slug, description="d")
