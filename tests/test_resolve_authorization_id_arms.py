"""Branch coverage for idempotency.resolve_authorization_id (issue #2229)."""

from __future__ import annotations

import pytest

from continuum.actions.idempotency import resolve_authorization_id

ARGS = {"invoice": "INV-20417", "customer": "acme-corporation"}


@pytest.mark.parametrize("action_type", ["", "   "])
def test_blank_action_type_is_refused(action_type: str) -> None:
    with pytest.raises(ValueError, match="action_type"):
        resolve_authorization_id(action_type, "k-1", ARGS)


def test_empty_explicit_key_is_refused() -> None:
    with pytest.raises(ValueError, match="idempotency key"):
        resolve_authorization_id("send_invoice", "", ARGS)


def test_explicit_key_ignores_arguments_and_depends_on_action_type() -> None:
    first = resolve_authorization_id("send_invoice", "k-1", ARGS)
    assert first == resolve_authorization_id("send_invoice", "k-1", {"other": "values-here"})
    assert first == resolve_authorization_id("send_invoice", "k-1", None)
    assert first != resolve_authorization_id("send_receipt", "k-1", ARGS)
    assert first != resolve_authorization_id("send_invoice", "k-2", ARGS)


def test_tokens_without_a_key_give_a_stable_id_that_ignores_key_order() -> None:
    first = resolve_authorization_id("send_invoice", None, ARGS)
    assert first is not None
    assert first == resolve_authorization_id(
        "send_invoice", None, dict(reversed(list(ARGS.items())))
    )
    assert first != resolve_authorization_id("send_receipt", None, ARGS)


@pytest.mark.parametrize("arguments", [None, {}, {"a": 1, "b": "x"}])
def test_arguments_without_distinctive_tokens_stay_unbound(arguments) -> None:
    assert resolve_authorization_id("send_invoice", None, arguments) is None


def test_a_ledger_with_no_history_falls_back_to_the_token_id() -> None:
    class EmptyLedger:
        def all(self) -> list:
            return []

    without = resolve_authorization_id("send_invoice", None, ARGS)
    assert resolve_authorization_id("send_invoice", None, ARGS, ledger=EmptyLedger()) == without


def test_a_ledger_with_history_but_no_unique_match_stays_unbound() -> None:
    class BusyLedger:
        def all(self) -> list:
            return [object()]

    assert resolve_authorization_id("send_invoice", None, ARGS, ledger=BusyLedger()) is None
