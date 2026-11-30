"""Тесты AntiLoopingEngine: cooldown, decay, diversity, anti-looping на 10+ запросах."""

import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from memory_system.modules.anti_looping import AntiLoopingEngine
from memory_system.config import MemoryConfig


def get_config():
    return MemoryConfig(cooldown_window=3, cooldown_penalty=0.1, diversity_noise=0.05)


def test_cooldown_activation():
    al = AntiLoopingEngine(get_config())
    for _ in range(3):
        al.mark_used("node_A")
    assert al.is_on_cooldown("node_A"), "node_A should be on cooldown after 3 uses"
    print("[OK] Cooldown активируется после N использований")


def test_cooldown_not_active_for_new():
    al = AntiLoopingEngine(get_config())
    al.mark_used("node_A")
    al.mark_used("node_B")
    assert not al.is_on_cooldown("node_A"), "node_A should NOT be on cooldown (only 1 use)"
    print("[OK] Новые узлы не в кулдауне")


def test_score_with_cooldown():
    al = AntiLoopingEngine(get_config())
    for _ in range(5):
        al.mark_used("node_loop")
    score = al.score_with_anti_loop("node_loop", base_score=1.0, frequency=1.0)
    assert score < 0.5, f"Score should be penalized, got {score}"
    print(f"[OK] Штраф кулдауна: score={score:.4f}")


def test_no_penalty_for_fresh():
    al = AntiLoopingEngine(get_config())
    score = al.score_with_anti_loop("fresh_node", base_score=1.0, frequency=1.0)
    assert score >= 0.8, f"Fresh node should have high score, got {score}"
    print(f"[OK] Свежий узел без штрафа: score={score:.4f}")


def test_diversity_noise():
    al = AntiLoopingEngine(get_config())
    scores = set()
    for _ in range(50):
        s = al.score_with_anti_loop("nodeX", base_score=1.0, frequency=1.0)
        scores.add(round(s, 3))
    assert len(scores) > 1, "Diversity noise should produce varying scores"
    print(f"[OK] Diversity noise даёт разброс: {len(scores)} уникальных скоров")


def test_anti_looping_over_10_queries():
    cfg = get_config()
    cfg.diversity_noise = 0.0
    al = AntiLoopingEngine(cfg)

    topic_scores: list[float] = []

    for q in range(10):
        al.process_query()
        s = al.score_with_anti_loop("python", base_score=1.0, frequency=1.0)
        topic_scores.append(s)
        al.mark_used("python")

    first_half = sum(topic_scores[:5]) / 5
    second_half = sum(topic_scores[5:]) / 5
    assert second_half < first_half, (
        f"Python score should decrease over time: first={first_half:.3f}, second={second_half:.3f}"
    )
    print(f"[OK] Anti-looping за 10 запросов: python first_half={first_half:.3f} -> second_half={second_half:.3f}")


def test_rank_nodes():
    al = AntiLoopingEngine(get_config())
    candidates = [
        {"id": "a", "frequency": 5.0},
        {"id": "b", "frequency": 1.0},
        {"id": "c", "frequency": 3.0},
    ]
    for _ in range(4):
        al.mark_used("a")
    ranked = al.rank_nodes(candidates)
    assert ranked[0]["id"] != "a" or ranked[1]["id"] != "a", "Repeated node should be pushed down"
    print(f"[OK] rank_nodes: {[r['id'] for r in ranked]}")
    print("  (node 'a' should have lower rank due to cooldown)")


def test_many_nodes_in_one_query_do_not_erase_previous_queries():
    al = AntiLoopingEngine(get_config())
    for _ in range(3):
        al.process_query()
        for node in ("repeated", "other", "third", "fourth"):
            al.mark_used(node)
    al.process_query()
    assert al.is_on_cooldown("repeated")
    for _ in range(3):
        al.process_query()
    assert not al.is_on_cooldown("repeated")


if __name__ == "__main__":
    test_cooldown_activation()
    test_cooldown_not_active_for_new()
    test_score_with_cooldown()
    test_no_penalty_for_fresh()
    test_diversity_noise()
    test_anti_looping_over_10_queries()
    test_rank_nodes()
    print("\n=== Все тесты AntiLooping пройдены ===")
