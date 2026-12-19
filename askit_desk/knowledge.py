"""Build and query the local AskIT Desk knowledge indexes."""

import argparse
import json
import os
from collections.abc import Iterator
from contextlib import closing
from itertools import batched
from pathlib import Path
import re
import shutil
import sqlite3
import tomllib
from typing import Annotated, Literal
from uuid import uuid4

from dotenv import dotenv_values
from pypdf import PdfReader
from pydantic import BaseModel, ConfigDict, Field

from askit_desk.knowledge_chunks import split_passages


PROJECT = Path(__file__).resolve().parents[1]
SEED = PROJECT / "data/seed/knowledge"
RUNTIME = PROJECT / "runtime/knowledge"
CHROMA_BATCH_SIZE = 64
MIN_COSINE_SIMILARITY = 0.25
QUERY_STOP_WORDS = frozenset(
    "a an and are as at be by can do does for from how i in is it my of on or the to what why with".split()
)
Service = Literal["vpn", "wifi", "account", "laptop", "email", "other"]
Text = Annotated[str, Field(min_length=1)]


class Article(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", str_strip_whitespace=True)
    article_id: Text
    title: Text
    body: Text
    service: Service
    version: Annotated[int, Field(ge=1)]
    source_ref: Text


class ArticleChunk(Article):
    chunk_number: int
    page_number: int | None

    @property
    def chunk_id(self) -> str:
        return f"{self.article_id}#chunk-{self.chunk_number}"

    @property
    def document(self) -> str:
        return f"{self.title}\n\n{self.body}"

    def metadata(self) -> dict:
        return self.model_dump(exclude={"body"}, exclude_none=True)


def _document_pages(path: Path) -> Iterator[tuple[int | None, str]]:
    if path.suffix.lower() == ".pdf":
        with path.open("rb") as stream:
            for number, page in enumerate(PdfReader(stream).pages, start=1):
                yield number, page.extract_text() or ""
    else:
        yield None, path.read_text(encoding="utf-8-sig")


def _document_chunks(path: Path, metadata: dict) -> Iterator[ArticleChunk]:
    fields = dict(metadata, article_id=path.stem, source_ref=f"data/seed/knowledge/{path.name}")
    number = 0
    for page_number, text in _document_pages(path):
        text = text.strip()
        title = fields.get("title")
        if isinstance(title, str) and (text == title or text.startswith(title + " ") or text.startswith(title + "\n")):
            text = text[len(title):]
        for passage in split_passages(text):
            number += 1
            yield ArticleChunk(**fields, body=passage, chunk_number=number, page_number=page_number)
    if not number:
        raise ValueError(f"No readable article body in {path.name}")


def load_articles(seed: Path) -> list[ArticleChunk]:
    """Load searchable chunks, checking source identity once per document."""
    articles = []
    seen = set()
    catalog_path = seed / "documents.toml"
    catalog = {}
    if catalog_path.is_file():
        with catalog_path.open("rb") as stream:
            catalog = tomllib.load(stream)
    for path in sorted(seed.iterdir()):
        suffix = path.suffix.lower()
        if suffix == ".json":
            article = Article.model_validate_json(path.read_bytes())
            fields = article.model_dump(exclude={"body"})
            chunks = [
                ArticleChunk(**fields, body=text, chunk_number=i, page_number=None)
                for i, text in enumerate(split_passages(article.body), start=1)
            ]
        elif suffix in {".pdf", ".txt"}:
            metadata = catalog.pop(path.name, None)
            if not isinstance(metadata, dict):
                raise ValueError(f"Missing metadata in documents.toml for {path.name}")
            chunks = list(_document_chunks(path, metadata))
        else:
            continue
        article = chunks[0]
        if article.article_id in seen:
            raise ValueError(f"Duplicate article ID in {path.name}")
        if article.article_id != path.stem or article.source_ref != f"data/seed/knowledge/{path.name}":
            raise ValueError(f"Article ID or citation does not match {path.name}")
        seen.add(article.article_id)
        articles.extend(chunks)
    if catalog:
        raise ValueError(f"Missing document files for catalog entries: {', '.join(sorted(catalog))}")
    if not articles:
        raise ValueError("No knowledge articles found.")
    return articles


def build_sqlite(directory: Path, articles: list[ArticleChunk]) -> None:
    with closing(sqlite3.connect(directory / "articles.sqlite")) as db, db:
        db.execute("""
            CREATE VIRTUAL TABLE articles USING fts5(
                chunk_id UNINDEXED, article_id UNINDEXED, title, body, service UNINDEXED,
                version UNINDEXED, source_ref UNINDEXED, page_number UNINDEXED
            )
        """)
        db.executemany("INSERT INTO articles VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [
            (a.chunk_id, a.article_id, a.title, a.body, a.service, a.version, a.source_ref, a.page_number)
            for a in articles
        ])
        rows = db.execute("SELECT chunk_id, version FROM articles")
        actual = dict(rows)

        expected = {}
        for article in articles:
            expected[article.chunk_id] = article.version

        if actual != expected:
            raise RuntimeError("FTS5 index verification failed.")


def chroma_collection(directory: Path, *, create: bool):
    import chromadb
    from chromadb.config import Settings
    from chromadb.utils.embedding_functions import DefaultEmbeddingFunction

    client = chromadb.PersistentClient(
        path=str(directory / "chroma"), settings=Settings(anonymized_telemetry=False)
    )
    embedding = DefaultEmbeddingFunction()  # Local ONNX all-MiniLM-L6-v2.
    if create:
        return client.create_collection("knowledge", embedding_function=embedding,
                                        configuration={"hnsw": {"space": "cosine"}})
    return client.get_collection("knowledge", embedding_function=embedding)


def build_chroma(directory: Path, articles: list[ArticleChunk]) -> None:
    """Embed the articles in batches and verify the stored chunk versions."""
    collection = chroma_collection(directory, create=True)
    for batch in batched(articles, CHROMA_BATCH_SIZE):
        collection.add(
            ids=[article.chunk_id for article in batch],
            documents=[article.document for article in batch],
            metadatas=[article.metadata() for article in batch],
        )

    stored = collection.get(include=["metadatas"])
    stored_chunks = zip(stored["ids"], stored["metadatas"], strict=True)
    actual = {}
    for chunk_id, metadata in stored_chunks:
        actual[chunk_id] = metadata["version"]

    expected = {}
    for article in articles:
        expected[article.chunk_id] = article.version

    if actual != expected:
        raise RuntimeError("Chroma index verification failed.")


def build_indexes(seed: Path = SEED, root: Path = RUNTIME) -> Path:
    """Build both indexes from the same articles, then publish them together."""
    articles = load_articles(seed)
    build_id = uuid4().hex
    build_directory = root / build_id
    build_directory.mkdir(parents=True)
    pending_marker = root / f"{build_id}.tmp"

    try:
        build_sqlite(build_directory, articles)
        build_chroma(build_directory, articles)

        # Switch readers to the new directory only after both indexes pass verification.
        pending_marker.write_text(build_id + "\n", encoding="ascii")
        pending_marker.replace(root / "active")
    except Exception:
        pending_marker.unlink(missing_ok=True)
        shutil.rmtree(build_directory)
        raise

    return build_directory


def configured_backend() -> str:
    config = dotenv_values(PROJECT / ".env")
    backend = (os.getenv("KB_SEARCH_BACKEND") or os.getenv("KNOWLEDGE_BACKEND")
               or config.get("KB_SEARCH_BACKEND") or config.get("KNOWLEDGE_BACKEND") or "chroma")
    if backend not in {"sqlite", "chroma"}:
        raise ValueError("KB_SEARCH_BACKEND must be sqlite or chroma.")
    return backend


def _search_sqlite(directory: Path, query: str, service: Service | None, top_k: int,
                   article_id: str | None) -> list[dict]:
    terms = [word for word in re.findall(r"\w+", query.casefold()) if word not in QUERY_STOP_WORDS]
    if not terms:
        return []
    expression = " OR ".join(f'"{word}"' for word in terms)
    uri = (directory / "articles.sqlite").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("""
            SELECT articles.*, -rank AS score
            FROM articles
            WHERE articles MATCH ? AND (? IS NULL OR service = ?)
              AND (? IS NULL OR article_id = ?)
            ORDER BY rank, chunk_id LIMIT ?
        """, (expression, service, service, article_id, article_id, top_k))
        matches = []
        for row in rows:
            match = dict(row)
            match["excerpt"] = match.pop("body")
            # Older indexes have no page column. Never infer a page on read.
            match.setdefault("page_number", None)
            matches.append(match)
        return matches


def _search_chroma(directory: Path, query: str, service: Service | None, top_k: int,
                   article_id: str | None) -> list[dict]:
    if not (directory / "chroma" / "chroma.sqlite3").is_file():
        raise RuntimeError("The Chroma knowledge index is missing.")
    collection = chroma_collection(directory, create=False)
    count = collection.count()
    if not count:
        return []
    filters = []
    if service:
        filters.append({"service": service})
    if article_id is not None:
        filters.append({"article_id": article_id})
    where = {"$and": filters} if len(filters) == 2 else next(iter(filters), None)
    result = collection.query(
        query_texts=[query], n_results=min(count, top_k),
        where=where,
        include=["documents", "metadatas", "distances"],
    )
    matches = []
    for chunk_id, document, metadata, distance in zip(
        result["ids"][0], result["documents"][0], result["metadatas"][0],
        result["distances"][0], strict=True,
    ):
        similarity = 1.0 - distance
        if similarity >= MIN_COSINE_SIMILARITY:
            matches.append({
                "chunk_id": chunk_id, "article_id": metadata["article_id"],
                "title": metadata["title"], "service": metadata["service"],
                "version": metadata["version"], "source_ref": metadata["source_ref"],
                "page_number": metadata.get("page_number"),
                "excerpt": document.partition("\n\n")[2], "score": similarity,
            })
    return matches


def search(
    query: str, backend: str, *, root: Path = RUNTIME, top_k: int = 3, service: Service | None = None,
    article_id: str | None = None,
) -> list[dict]:
    if not 1 <= len(query.strip()) <= 500 or not 1 <= top_k <= 5:
        raise ValueError("Use a 1–500 character query and top_k between 1 and 5.")
    marker = root / "active"
    if not marker.is_file():
        raise RuntimeError("Build both indexes with python -m askit_desk.knowledge index")
    generation = marker.read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[0-9a-f]{32}", generation):
        raise ValueError("Invalid knowledge index generation.")
    directory = root / generation
    if backend == "sqlite":
        return _search_sqlite(directory, query, service, top_k, article_id)
    if backend == "chroma":
        return _search_chroma(directory, query, service, top_k, article_id)
    raise ValueError("Unsupported knowledge search backend.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("index")
    commands.add_parser("search").add_argument("query")
    args = parser.parse_args()
    if args.command == "index":
        print(f"Published SQLite and Chroma indexes in {build_indexes()}")
    else:
        backend = configured_backend()
        print(json.dumps({"backend": backend, "hits": search(args.query, backend)}, indent=2))


if __name__ == "__main__":
    main()
