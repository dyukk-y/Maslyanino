"""Поиск по базе с учётом словоформ (FTS5 по леммам)."""

from datetime import timedelta

from sqlalchemy import column, select, table, text
from sqlalchemy.orm import Session

from vestnik.db.models import Post, PostStatus, now
from vestnik.pipeline.text import lemmas

FTS = table("posts_fts", column("rowid"))
VISIBLE = (PostStatus.PUBLISHED, PostStatus.ARCHIVED)
STOP = {
    "и",
    "в",
    "на",
    "с",
    "по",
    "для",
    "о",
    "об",
    "к",
    "у",
    "из",
    "за",
    "от",
    "до",
    "не",
    "а",
    "но",
    "что",
    "как",
    "где",
    "когда",
    "ли",
    "быть",
    "мочь",
    "есть",
    "какой",
    "кто",
    "это",
    "я",
    "вы",
    "подсказать",
    "сказать",
    "маслянино",
}


def index(s: Session, post: Post) -> None:
    unindex(s, post.id)
    s.execute(
        text("INSERT INTO posts_fts(rowid, lemmas) VALUES (:id, :l)"),
        {"id": post.id, "l": " ".join(lemmas(f"{post.title} {post.body}"))},
    )


def unindex(s: Session, post_id: int) -> None:
    s.execute(text("DELETE FROM posts_fts WHERE rowid = :id"), {"id": post_id})


def query_terms(query: str) -> list[str]:
    terms = [w for w in dict.fromkeys(lemmas(query)) if w not in STOP and (len(w) > 1 or w.isdigit())]
    return terms[:10]


def find(
    s: Session,
    query: str,
    topic_id: int | None = None,
    days: int | None = None,
    limit: int = 5,
    offset: int = 0,
) -> list[Post]:
    """Сначала посты, где есть все слова, затем — хотя бы часть."""
    terms = query_terms(query)
    if not terms:
        return []
    for glue in (" AND ", " OR "):
        # слова состоят только из букв и цифр, кавычки не дают FTS5 принять их за операторы
        match = glue.join(f'"{t}"' for t in terms)
        q = (
            select(Post)
            .join(FTS, FTS.c.rowid == Post.id)
            .where(text("posts_fts MATCH :m").bindparams(m=match), Post.status.in_(VISIBLE))
            .order_by(text("bm25(posts_fts)"), Post.published_at.desc())
            .limit(limit)
            .offset(offset)
        )
        if topic_id:
            q = q.where(Post.topic_id == topic_id)
        if days:
            q = q.where(Post.published_at >= now() - timedelta(days=days))
        found = list(s.scalars(q))
        if found or len(terms) == 1:
            return found
    return []
