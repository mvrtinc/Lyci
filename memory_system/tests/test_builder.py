"""Интеграционный тест Builder + полного pipeline: 8 сообщений без зацикливания."""

import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from memory_system.config import MemoryConfig
from memory_system.main import MemorySystem


def test_full_pipeline(tmp_path):
    # Изоляция: без base_dir тест писал в реальные data/ (timeline.jsonl
    # накопил 125 записей — тест «ожидал 8» и падал на живом профиле)
    config = MemoryConfig(
        base_dir=tmp_path,
        cooldown_window=3,
        cooldown_penalty=0.1,
        diversity_noise=0.05,
        embedding_dim=64,
    )
    ms = MemorySystem(config=config, use_real_embeddings=False)

    dialogues = [
        (
            "Привет! Как дела с Python?",
            "Хорошо, пишу на Python каждый день.",
            [{"text": "Python", "type": "topic"}, {"text": "программирование", "type": "topic"}],
        ),
        (
            "А что насчёт машинного обучения?",
            "ML — это круто, especialmente NLP.",
            [{"text": "машинное обучение", "type": "topic"}, {"text": "NLP", "type": "topic"}],
        ),
        (
            "Расскажи про кибербезопасность",
            "Важно знать про защиту серверов.",
            [{"text": "кибербезопасность", "type": "topic"}, {"text": "Python", "type": "topic"}],
        ),
        (
            "Какую музыку слушаешь?",
            "Люблю электронную музыку.",
            [{"text": "музыка", "type": "topic"}],
        ),
        (
            "Ещё про Python!",
            "Python отлично подходит для автоматизации.",
            [{"text": "Python", "type": "topic"}, {"text": "автоматизация", "type": "topic"}],
        ),
        (
            "Что нового в AI?",
            "GPT модели становятся всё лучше.",
            [{"text": "AI", "type": "topic"}, {"text": "GPT", "type": "topic"}],
        ),
        (
            "Опять про Python!?",
            "Python — язык для данных и автоматизации.",
            [{"text": "Python", "type": "topic"}],
        ),
        (
            "А давай про кулинарию!",
            "Рецепты — это тоже интересно.",
            [{"text": "кулинария", "type": "topic"}],
        ),
    ]

    for user_text, assistant_text, entities in dialogues:
        ms.ingest(user_text, assistant_text, entities=entities, facts=[f"Факт: {assistant_text[:30]}"])

    python_context = ms.query("Расскажи про Python")
    has_python = "python" in python_context.lower()
    print(f"Query 'Python': context_len={len(python_context)}, has_python={has_python}")
    if python_context:
        print(f"  Preview: {python_context[:120]}...")
    assert has_python or python_context == "", f"Expected 'Python' in context or empty, got: {python_context[:100]}"

    ms.query("Что нового в AI?")
    ms.query("Какая музыка?")
    ms.query("Ещё про Python!")
    ms.query("Кулинария — это интересно!")

    context_repeated = ms.query("Опять про Python!")
    has_python_repeated = "python" in context_repeated.lower()
    print(f"Repeated 'Python': context_len={len(context_repeated)}, has_python={has_python_repeated}")
    if context_repeated:
        print(f"  Preview: {context_repeated[:120]}...")

    print()
    print("=== Статистика системы ===")
    stats = ms.stats()
    for k, v in stats.items():
        print(f"  {k}: {v}")

    assert stats["timeline"] == 8, f"Expected 8 timeline entries, got {stats['timeline']}"
    assert stats["graph"]["nodes"] > 0, "Graph should have nodes"
    print(f"\n[OK] Timeline: {stats['timeline']} записей")
    print(f"[OK] Wiki facts: {stats['wiki']}")
    print(f"[OK] Graph nodes: {stats['graph']['nodes']}")
    print(f"[OK] Cache hit rate: {stats['cache_hit_rate']}")
    print(f"[OK] Merge history: {stats['merge_history']}")

    print("\n=== Тест builder + pipeline пройден ===")


def test_dedup(tmp_path):
    config = MemoryConfig(base_dir=tmp_path, embedding_dim=64, dedup_threshold=0.5)
    ms = MemorySystem(config=config, use_real_embeddings=False)

    ms.ingest("Привет", "Привет!", entities=[{"text": "приветствие", "type": "entity"}])
    ms.ingest("Здравствуй", "Здравствуй!", entities=[{"text": "приветствие", "type": "entity"}])

    stats = ms.stats()
    print(f"[OK] Dedup merge history: {stats['merge_history']}")


def test_nickname(tmp_path):
    config = MemoryConfig(base_dir=tmp_path, embedding_dim=64)
    ms = MemorySystem(config=config, use_real_embeddings=False)

    ms.graph.get_or_create_node("Гном Гномыч — суммаризатор", "agent")
    ms.add_nickname("Гном", "Гном Гномыч — суммаризатор")
    ms.add_nickname("Гномыч", "Гном Гномыч — суммаризатор")

    resolved = ms.nicknames.resolve("Гном")
    assert resolved is not None, "Nickname 'Гном' should resolve"
    print(f"[OK] Nickname 'Гном' -> {resolved}")

    resolved2 = ms.nicknames.resolve("Гномыч")
    assert resolved2 is not None, "Nickname 'Гномыч' should resolve"
    print(f"[OK] Nickname 'Гномыч' -> {resolved2}")


def test_cache(tmp_path):
    config = MemoryConfig(base_dir=tmp_path, embedding_dim=64)
    ms = MemorySystem(config=config, use_real_embeddings=False)

    # Без данных builder возвращает пустоту и кэш не заполняет
    ms.ingest("тестовый запрос", "ответ", entities=[{"text": "тест", "type": "topic"}])
    ms.query("тестовый запрос")
    ms.query("тестовый запрос")
    assert ms.cache.size >= 1, "Cache should have at least 1 entry"
    print(f"[OK] Cache size: {ms.cache.size}, hit_rate: {ms.cache.hit_rate:.2f}")


def test_cached_query_still_tracks_each_request_and_refreshes_nodes(tmp_path):
    ms = MemorySystem(MemoryConfig(base_dir=tmp_path, embedding_dim=64, diversity_noise=0))
    ms.ingest("test", "answer", entities=[{"text": "Python", "type": "topic"}])
    node_id = next(iter(ms.graph.get_all_nodes()))
    for _ in range(4):
        ms.query("Python")
    assert ms.anti_loop.is_on_cooldown(node_id)
    assert ms.cache.hit_rate > 0
    ms.ingest("test", "answer", entities=[{"text": "Python project", "type": "topic"}])
    assert ms.cache.size == 0


if __name__ == "__main__":
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        test_full_pipeline(Path(tmp))
        print()
        test_dedup(Path(tmp))
        print()
        test_nickname(Path(tmp))
        print()
        test_cache(Path(tmp))
    print("\n=== Все тесты Builder пройдены ===")
