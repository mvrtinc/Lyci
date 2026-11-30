# ============================================================
# RAG: identity + user + experience (самообучение)
# ============================================================

import json
import logging
import re
import uuid
from datetime import datetime
from pathlib import Path

from config import (
    DEFAULT_LUCY_FACTS,
    EXPERIENCE_MEMORY_DIR,
    LUCY_MEMORY_DIR,
    RAG_COLLECTION_EXPERIENCE,
    RAG_COLLECTION_LUCY,
    RAG_COLLECTION_USER,
    USER_MEMORY_DIR,
    AppConfig,
)
from core.fact_validation import (
    is_deprecated_experience,
    is_valid_lucy_fact,
    is_valid_user_fact,
    normalize_fact,
)

logger = logging.getLogger("lucy.rag")

RECALL_QUERY_WORDS: tuple[str, ...] = (
    "помнишь",
    "помню",
    "вспомни",
    "вспомнишь",
    "напомни",
    "недавно",
    "только что",
    "что мы",
    "что делали",
    "делали мы",
    "расскажи что",
    "раньше",
    "в прошлый раз",
    "сегодня мы",
    "недавнем",
    "прошлый раз",
    "до этого",
    "минуту назад",
    "час назад",
)


def _is_recall_query(query: str) -> bool:
    lower = query.lower()
    return any(word in lower for word in RECALL_QUERY_WORDS)


def _experience_document(question: str, answer: str) -> str:
    return f"Вопрос: {question.strip()}\nОтвет: {answer.strip()}"


def _guess_tags(question: str) -> list[str]:
    words = re.findall(r"[а-яёa-z]{4,}", question.lower())
    return list(dict.fromkeys(words))[:5]


def _tags_to_str(tags: list[str] | None) -> str:
    return ",".join(tags or [])


def _tags_from_str(tags: str) -> list[str]:
    if not tags:
        return []
    return [tag.strip() for tag in tags.split(",") if tag.strip()]


class ExperienceMixin:
    """Методы накопления и поиска опыта диалогов."""

    def add_experience(
        self,
        question: str,
        answer: str,
        rating: int,
        tags: list[str] | None = None,
    ) -> str:
        raise NotImplementedError

    def find_similar_experiences(
        self,
        question: str,
        min_rating: int | None = None,
        top_k: int | None = None,
    ) -> list[dict]:
        raise NotImplementedError

    def get_recent_experiences(
        self,
        top_k: int | None = None,
        min_rating: int | None = None,
    ) -> list[dict]:
        raise NotImplementedError

    def search(self, query: str, collection: str, top_k: int | None = None) -> list[str]:
        raise NotImplementedError

    def _experience_context_block(self, user_query: str) -> str:
        experiences = self.find_similar_experiences(user_query)
        if not experiences:
            return ""
        lines = [
            f"- [{item['rating']}/5] {item['text']}"
            for item in experiences
            if not is_deprecated_experience(item["text"])
        ]
        if not lines:
            return ""
        return "Похожий успешный опыт:\n" + "\n".join(lines)


def assemble_rag_context(
    rag: ExperienceMixin,
    user_query: str,
    recent_dialogue: str = "",
    extra_context: str = "",
) -> str:
    parts: list[str] = []
    if recent_dialogue.strip():
        parts.append(
            "Недавний диалог (уже произошёл — опирайся на него в первую очередь):\n"
            + recent_dialogue.strip()
        )

    if extra_context.strip():
        parts.append("Дополнительный контекст памяти:\n" + extra_context.strip())

    lucy_facts = rag.search(user_query, RAG_COLLECTION_LUCY)
    user_facts = rag.search(user_query, RAG_COLLECTION_USER)

    if _is_recall_query(user_query):
        recent_experiences = rag.get_recent_experiences(
            top_k=max(rag.config.rag_experience_top_k, 5),
        )
        if recent_experiences:
            lines = [
                f"- [{item['rating']}/5] {item['text']}"
                for item in recent_experiences
                if not is_deprecated_experience(item["text"])
            ]
            if lines:
                parts.append("Недавний успешный опыт:\n" + "\n".join(lines))
    else:
        experience_block = rag._experience_context_block(user_query)
        if experience_block:
            parts.append(experience_block)

    if lucy_facts:
        parts.append("О Люси:\n" + "\n".join(f"- {f}" for f in lucy_facts))
    if user_facts:
        parts.append("О пользователе:\n" + "\n".join(f"- {f}" for f in user_facts))
    return "\n\n".join(parts)


class SimpleMemoryRAG(ExperienceMixin):
    """Простая память в JSON — работает всегда, без интернета."""

    def __init__(self, config: AppConfig):
        self.config = config
        self._lucy_path = LUCY_MEMORY_DIR / "facts.json"
        self._user_path = USER_MEMORY_DIR / "facts.json"
        self._experience_path = EXPERIENCE_MEMORY_DIR / "experiences.json"
        self._lucy_facts: list[str] = []
        self._user_facts: list[str] = []
        self._experiences: list[dict] = []
        self._load()
        if not self._lucy_facts:
            for fact in DEFAULT_LUCY_FACTS:
                self.add_lucy_fact(fact)
            logger.info("Добавлены стартовые факты о Люси (простой режим)")

    def _load(self) -> None:
        self._lucy_facts = self._read_facts_json(self._lucy_path)
        self._user_facts = self._read_facts_json(self._user_path)
        self._experiences = self._read_experience_json()

    def _read_facts_json(self, path: Path) -> list[str]:
        if not path.exists():
            return []
        try:
            with open(path, encoding="utf-8") as file:
                data = json.load(file)
            return [str(item) for item in data if str(item).strip()]
        except (json.JSONDecodeError, OSError):
            return []

    def _read_experience_json(self) -> list[dict]:
        if not self._experience_path.exists():
            return []
        try:
            with open(self._experience_path, encoding="utf-8") as file:
                data = json.load(file)
            return data if isinstance(data, list) else []
        except (json.JSONDecodeError, OSError):
            return []

    def _save_facts(self, path: Path, facts: list[str]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as file:
            json.dump(facts, file, ensure_ascii=False, indent=2)

    def _save_experiences(self) -> None:
        self._experience_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._experience_path, "w", encoding="utf-8") as file:
            json.dump(self._experiences, file, ensure_ascii=False, indent=2)

    def add_lucy_fact(self, text: str) -> None:
        text = text.strip()
        if text and is_valid_lucy_fact(text) and text not in self._lucy_facts:
            self._lucy_facts.append(text)
            self._save_facts(self._lucy_path, self._lucy_facts)

    def add_user_fact(self, text: str) -> None:
        text = text.strip()
        if not text or not is_valid_user_fact(text):
            return
        # Нормализованный дедуп: «Саша», «саша!» и « Саша » — один факт
        key = normalize_fact(text)
        if any(normalize_fact(f) == key for f in self._user_facts):
            return
        self._user_facts.append(text)
        self._save_facts(self._user_path, self._user_facts)

    def add_experience(
        self,
        question: str,
        answer: str,
        rating: int,
        tags: list[str] | None = None,
    ) -> str:
        question = question.strip()
        answer = answer.strip()
        if not question or not answer:
            return ""

        doc_id = f"exp_{int(datetime.now().timestamp() * 1000)}"
        entry = {
            "id": doc_id,
            "document": _experience_document(question, answer),
            "rating": int(rating),
            "tags": tags or _guess_tags(question),
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "question": question,
        }
        self._experiences.append(entry)
        self._save_experiences()
        logger.info("Опыт сохранён (rating=%s, id=%s)", rating, doc_id)
        return doc_id

    def find_similar_experiences(
        self,
        question: str,
        min_rating: int | None = None,
        top_k: int | None = None,
    ) -> list[dict]:
        min_rating = min_rating if min_rating is not None else self.config.rag_experience_min_rating
        top_k = top_k or self.config.rag_experience_top_k

        filtered = [exp for exp in self._experiences if int(exp.get("rating", 0)) >= min_rating]
        if not filtered:
            return []

        query_words = set(question.lower().split())
        scored: list[tuple[float, dict]] = []
        for exp in filtered:
            text = str(exp.get("document", ""))
            overlap = len(query_words & set(text.lower().split()))
            score = overlap + int(exp.get("rating", 0)) * 0.1
            scored.append((score, exp))

        scored.sort(key=lambda item: (item[0], item[1].get("rating", 0)), reverse=True)
        if scored and scored[0][0] > 0:
            picked = [item[1] for item in scored[:top_k]]
        else:
            picked = sorted(filtered, key=lambda e: e.get("rating", 0), reverse=True)[:top_k]

        return [
            {
                "text": item.get("document", ""),
                "rating": int(item.get("rating", 0)),
                "tags": item.get("tags", []),
            }
            for item in picked
            if not is_deprecated_experience(str(item.get("document", "")))
        ]

    def get_recent_experiences(
        self,
        top_k: int | None = None,
        min_rating: int | None = None,
    ) -> list[dict]:
        top_k = top_k or self.config.rag_experience_top_k
        min_rating = min_rating if min_rating is not None else self.config.rag_experience_min_rating

        filtered = [exp for exp in self._experiences if int(exp.get("rating", 0)) >= min_rating]
        filtered.sort(key=lambda item: str(item.get("timestamp", "")), reverse=True)

        return [
            {
                "text": item.get("document", ""),
                "rating": int(item.get("rating", 0)),
                "tags": item.get("tags", []),
            }
            for item in filtered[:top_k]
            if not is_deprecated_experience(str(item.get("document", "")))
        ]

    def search(self, query: str, collection: str, top_k: int | None = None) -> list[str]:
        top_k = top_k or self.config.rag_top_k
        if collection == RAG_COLLECTION_EXPERIENCE:
            return [item["text"] for item in self.find_similar_experiences(query, top_k=top_k)]

        facts = self._lucy_facts if collection == RAG_COLLECTION_LUCY else self._user_facts
        if not facts:
            return []

        query_words = set(query.lower().split())
        scored: list[tuple[int, str]] = []
        for fact in facts:
            score = len(query_words & set(fact.lower().split()))
            scored.append((score, fact))

        scored.sort(key=lambda item: item[0], reverse=True)
        if scored and scored[0][0] > 0:
            return [fact for _, fact in scored[:top_k]]
        return facts[:top_k]

    def build_context(
        self,
        user_query: str,
        recent_dialogue: str = "",
        extra_context: str = "",
    ) -> str:
        return assemble_rag_context(self, user_query, recent_dialogue, extra_context)

    def extract_and_save_facts(self, user_text: str, assistant_text: str, llm_extract) -> list[str]:
        facts = llm_extract(user_text, assistant_text)
        for fact in facts:
            self.add_user_fact(fact)
        if facts:
            logger.info("Сохранено фактов о пользователе: %d", len(facts))
        return facts


class ChromaRAG(ExperienceMixin):
    """ChromaDB с семантическим поиском."""

    def __init__(self, config: AppConfig):
        import chromadb
        from chromadb.utils import embedding_functions

        self.config = config
        self._embedding_fn = embedding_functions.ONNXMiniLM_L6_V2()
        self._client = chromadb.PersistentClient(path=str(config.chroma_db_dir))
        self._lucy = self._client.get_or_create_collection(
            RAG_COLLECTION_LUCY,
            embedding_function=self._embedding_fn,
        )
        self._user = self._client.get_or_create_collection(
            RAG_COLLECTION_USER,
            embedding_function=self._embedding_fn,
        )
        self._experience = self._client.get_or_create_collection(
            RAG_COLLECTION_EXPERIENCE,
            embedding_function=self._embedding_fn,
        )
        self._seed_lucy_facts()

    def _seed_lucy_facts(self) -> None:
        if self._lucy.count() > 0:
            return
        for fact in DEFAULT_LUCY_FACTS:
            self.add_lucy_fact(fact)
        logger.info("Добавлены стартовые факты о Люси (ChromaDB)")

    def _add_fact(self, collection, text: str) -> None:
        text = text.strip()
        if not text:
            return
        collection.add(documents=[text], ids=[str(uuid.uuid4())])

    def add_lucy_fact(self, text: str) -> None:
        if is_valid_lucy_fact(text.strip()):
            self._add_fact(self._lucy, text)

    def add_user_fact(self, text: str) -> None:
        text = text.strip()
        if not text or not is_valid_user_fact(text):
            return
        # Нормализованный дедуп: сверяемся с уже сохранёнными документами
        key = normalize_fact(text)
        existing = self._user.get(include=["documents"]).get("documents") or []
        if any(normalize_fact(d) == key for d in existing):
            return
        self._add_fact(self._user, text)

    def add_experience(
        self,
        question: str,
        answer: str,
        rating: int,
        tags: list[str] | None = None,
    ) -> str:
        question = question.strip()
        answer = answer.strip()
        if not question or not answer:
            return ""

        doc_id = f"exp_{int(datetime.now().timestamp() * 1000)}"
        tag_list = tags or _guess_tags(question)
        self._experience.add(
            documents=[_experience_document(question, answer)],
            metadatas=[
                {
                    "rating": int(rating),
                    "tags": _tags_to_str(tag_list),
                    "timestamp": datetime.now().isoformat(timespec="seconds"),
                    "question": question[:500],
                }
            ],
            ids=[doc_id],
        )
        logger.info("Опыт сохранён в ChromaDB (rating=%s, id=%s)", rating, doc_id)
        return doc_id

    def find_similar_experiences(
        self,
        question: str,
        min_rating: int | None = None,
        top_k: int | None = None,
    ) -> list[dict]:
        min_rating = min_rating if min_rating is not None else self.config.rag_experience_min_rating
        top_k = top_k or self.config.rag_experience_top_k

        if self._experience.count() == 0:
            return []

        fetch_n = min(max(top_k * 3, top_k), self._experience.count())
        try:
            result = self._experience.query(
                query_texts=[question],
                n_results=fetch_n,
                where={"rating": {"$gte": min_rating}},
            )
        except Exception as error:
            logger.warning("Фильтр опыта по рейтингу не сработал: %s", error)
            try:
                result = self._experience.query(
                    query_texts=[question],
                    n_results=fetch_n,
                )
            except Exception as inner_error:
                logger.error("Ошибка поиска опыта: %s", inner_error)
                return []

        documents = (result.get("documents") or [[]])[0]
        metadatas = (result.get("metadatas") or [[]])[0]
        experiences: list[dict] = []

        for doc, meta in zip(documents, metadatas):
            if not doc:
                continue
            rating = int((meta or {}).get("rating", 0))
            if rating < min_rating:
                continue
            experiences.append(
                {
                    "text": doc,
                    "rating": rating,
                    "tags": _tags_from_str(str((meta or {}).get("tags", ""))),
                }
            )

        experiences.sort(key=lambda item: item["rating"], reverse=True)
        return experiences[:top_k]

    def get_recent_experiences(
        self,
        top_k: int | None = None,
        min_rating: int | None = None,
    ) -> list[dict]:
        top_k = top_k or self.config.rag_experience_top_k
        min_rating = min_rating if min_rating is not None else self.config.rag_experience_min_rating

        if self._experience.count() == 0:
            return []

        try:
            result = self._experience.get(
                include=["documents", "metadatas"],
            )
        except Exception as error:
            logger.error("Ошибка чтения опыта: %s", error)
            return []

        documents = result.get("documents") or []
        metadatas = result.get("metadatas") or []
        experiences: list[dict] = []

        for doc, meta in zip(documents, metadatas):
            if not doc:
                continue
            rating = int((meta or {}).get("rating", 0))
            if rating < min_rating:
                continue
            experiences.append(
                {
                    "text": doc,
                    "rating": rating,
                    "tags": _tags_from_str(str((meta or {}).get("tags", ""))),
                    "timestamp": str((meta or {}).get("timestamp", "")),
                }
            )

        experiences.sort(key=lambda item: item.get("timestamp", ""), reverse=True)
        return [
            {
                "text": item["text"],
                "rating": item["rating"],
                "tags": item["tags"],
            }
            for item in experiences[:top_k]
        ]

    def search(self, query: str, collection: str, top_k: int | None = None) -> list[str]:
        top_k = top_k or self.config.rag_top_k
        if collection == RAG_COLLECTION_EXPERIENCE:
            return [item["text"] for item in self.find_similar_experiences(query, top_k=top_k)]

        if collection == RAG_COLLECTION_LUCY:
            target = self._lucy
        else:
            target = self._user

        if target.count() == 0:
            return []
        try:
            result = target.query(query_texts=[query], n_results=min(top_k, target.count()))
            documents = result.get("documents") or [[]]
            return [doc for doc in documents[0] if doc]
        except Exception as error:
            logger.error("Ошибка поиска RAG (%s): %s", collection, error)
            return []

    def build_context(
        self,
        user_query: str,
        recent_dialogue: str = "",
        extra_context: str = "",
    ) -> str:
        return assemble_rag_context(self, user_query, recent_dialogue, extra_context)

    def extract_and_save_facts(self, user_text: str, assistant_text: str, llm_extract) -> list[str]:
        facts = llm_extract(user_text, assistant_text)
        for fact in facts:
            self.add_user_fact(fact)
        if facts:
            logger.info("Сохранено фактов о пользователе: %d", len(facts))
        return facts


def create_rag(config: AppConfig):
    """Простая память по умолчанию; ChromaDB — если включено в config."""
    if not config.rag_use_chroma:
        logger.info("RAG: простой режим (JSON)")
        return SimpleMemoryRAG(config)

    try:
        rag = ChromaRAG(config)
        logger.info("RAG: ChromaDB (identity + user + experience)")
        return rag
    except Exception as error:
        logger.warning("ChromaDB недоступен (%s), используем простой режим", error)
        return SimpleMemoryRAG(config)


RAGSystem = create_rag
