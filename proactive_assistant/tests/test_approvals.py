"""Снимки параметров и конкурирующие ответы файлового адаптера."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from assistant.approvals import ActionSnapshot, ApprovalManager


def test_snapshot_does_not_change_with_original_or_decoded_params():
    original = {"target": "first.txt", "nested": {"value": [1, 2]}}
    snapshot = ActionSnapshot.capture("write", original)
    original["nested"]["value"].append(3)
    decoded = snapshot.params
    decoded["target"] = "second.txt"
    assert snapshot.params == {"target": "first.txt", "nested": {"value": [1, 2]}}
    assert snapshot.action_hash != ActionSnapshot.capture("write", original).action_hash
    assert snapshot.action_hash != ActionSnapshot.capture("delete", snapshot.params).action_hash


def test_hash_is_stable_across_key_order_and_jsonb_numbers():
    first = ActionSnapshot.capture("write", {"name": "Люси", "value": 1.0, "small": 1e-7})
    second = ActionSnapshot.capture("write", {"small": 0.0000001, "value": 1, "name": "Люси"})
    assert first.action_hash == second.action_hash


@pytest.mark.parametrize("ttl", [0, -1, float("nan"), float("inf")])
def test_invalid_ttl_cannot_create_approval(ttl):
    with pytest.raises(ValueError):
        ApprovalManager().create(ActionSnapshot.capture("write", {}), ttl)


def test_concurrent_answers_have_one_winner():
    manager = ApprovalManager()
    snapshot = ActionSnapshot.capture("write", {"target": "one.txt"})
    request_id = manager.create(snapshot, 120)
    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(lambda _: manager.resolve(request_id, True), range(20)))
    assert sum(results) == 1
    assert manager.wait(request_id, snapshot)
    assert not manager.wait(request_id, snapshot)
    manager.discard(request_id)


def test_approval_cannot_authorize_other_parameters():
    manager = ApprovalManager()
    snapshot = ActionSnapshot.capture("write", {"target": "one.txt"})
    request_id = manager.create(snapshot, 120)
    assert manager.resolve(request_id, True)
    changed = ActionSnapshot.capture("write", {"target": "two.txt"})
    assert not manager.wait(request_id, changed)
    assert not manager.wait(request_id, snapshot)
    manager.discard(request_id)
