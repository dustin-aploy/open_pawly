"""First-class Knowledge Base adapter (`pawly.Knowledge`) — zero external dependencies.

Plug in ANY knowledge source alongside your skills:
  - Local folders or files (`.md`, `.txt`, `.json`, `.jsonl`, `.csv`, `.yaml`)
  - In-memory document lists / dicts
  - Custom enterprise RAG / Vector DB / Elasticsearch / Milvus search & read functions

Automatically exposes three clean, cache-friendly read-only tools:
  - `kb_search(query, top_k=5)`: hybrid English + CJK BM25 relevance search
  - `kb_grep(pattern, max_hits=10)`: exact keyword / regex search across policy clauses
  - `kb_read(doc_id)`: read full policy / knowledge document with exact structure preserved
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import re
from typing import Any, Callable, Iterable, Mapping, Sequence

_TEXT_EXTENSIONS = frozenset({".md", ".txt", ".markdown", ".rst", ".csv", ".yaml", ".yml", ".json", ".jsonl"})
_EN_TOKEN_RE = re.compile(r"[a-z0-9_]+", re.IGNORECASE)
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")


def _tokenize(text: str) -> list[str]:
    """Bilingual (English + CJK bigram/unigram) tokenizer using pure stdlib."""
    tokens = [t.lower() for t in _EN_TOKEN_RE.findall(text)]
    for run in _CJK_RUN_RE.findall(text):
        if len(run) == 1:
            tokens.append(run)
        else:
            # Bigrams capture CJK multi-character phrases cleanly without external tokenizers
            for i in range(len(run) - 1):
                tokens.append(run[i : i + 2])
            for ch in run:
                tokens.append(ch)
    return tokens


@dataclass(slots=True)
class KnowledgeDoc:
    doc_id: str
    title: str
    content: str
    source: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


class Knowledge:
    """Unified Knowledge Base for Pawly Agents (local docs OR custom enterprise RAG).

    Examples:
        # 1. Local folder of Markdown / JSON / TXT policy docs
        kb = pawly.Knowledge("./policies")

        # 2. Multiple folders / files
        kb = pawly.Knowledge(["./policies", "./faq.md"])

        # 3. Custom enterprise RAG / Vector DB
        kb = pawly.Knowledge(
            search=lambda query, top_k=5: my_milvus.search(query, limit=top_k),
            read=lambda doc_id: my_doc_store.get(doc_id),
            doc_count=700,
        )
    """

    def __init__(
        self,
        sources: str | Path | Sequence[Any] | Mapping[str, str] | None = None,
        *,
        search: Callable[..., Any] | None = None,
        read: Callable[..., Any] | None = None,
        grep: Callable[..., Any] | None = None,
        doc_count: int | None = None,
        prefix: str = "kb",
    ) -> None:
        self.prefix = re.sub(r"[^a-z0-9_]+", "_", prefix.strip().lower()).strip("_") or "kb"
        self._custom_search = search
        self._custom_read = read
        self._custom_grep = grep
        self._docs: dict[str, KnowledgeDoc] = {}
        self._doc_tf: dict[str, Counter[str]] = {}
        self._doc_len: dict[str, int] = {}
        self._df: Counter[str] = Counter()
        self._avg_len: float = 1.0
        self._explicit_doc_count = doc_count

        if sources is not None:
            self.add(sources)

    @property
    def docs(self) -> list[KnowledgeDoc]:
        """Return all locally loaded knowledge documents."""
        return list(self._docs.values())

    @property
    def doc_count(self) -> int:
        if self._explicit_doc_count is not None:
            return max(self._explicit_doc_count, len(self._docs))
        return len(self._docs)

    def to_cloud_docs(self) -> list[dict[str, str]]:
        """Export registered local documents for Pawly Cloud Plane 3D Hybrid RRF KB."""
        return [
            {"id": doc.doc_id, "title": doc.title, "content": doc.content}
            for doc in self._docs.values()
        ]

    def add(self, source: str | Path | Sequence[Any] | Mapping[str, Any] | KnowledgeDoc) -> int:
        """Index a file, folder, doc dict, or list of sources into this Knowledge Base."""
        added = 0
        if isinstance(source, Knowledge):
            for doc in source._docs.values():
                self._index_doc(doc)
                added += 1
            return added
        if isinstance(source, KnowledgeDoc):
            self._index_doc(source)
            return 1
        if isinstance(source, (str, Path)):
            p = Path(source)
            if p.is_dir():
                for child in sorted(p.rglob("*")):
                    if child.is_file() and child.suffix.lower() in _TEXT_EXTENSIONS and not child.name.startswith("."):
                        added += self._load_file(child, root=p)
            elif p.is_file():
                added += self._load_file(p, root=p.parent)
            else:
                # Treat raw string with spaces/newlines as inline doc only if not looking like a missing path
                raise FileNotFoundError(f"Knowledge source path not found: {p}")
            self._recompute_stats()
            return added
        if isinstance(source, Mapping):
            # Single doc dict {"id": ..., "content": ...} OR {"doc_id": "content", ...}
            if "content" in source and ("id" in source or "doc_id" in source or "title" in source):
                did = str(source.get("doc_id") or source.get("id") or source.get("title"))
                title = str(source.get("title") or did)
                self._index_doc(KnowledgeDoc(doc_id=did, title=title, content=str(source["content"])))
                self._recompute_stats()
                return 1
            for key, val in source.items():
                self._index_doc(KnowledgeDoc(doc_id=str(key), title=str(key), content=str(val)))
                added += 1
            self._recompute_stats()
            return added
        if isinstance(source, Iterable):
            for item in source:
                added += self.add(item)
            self._recompute_stats()
            return added
        raise TypeError(f"Unsupported knowledge source: {type(source).__name__}")

    def _load_file(self, path: Path, *, root: Path) -> int:
        raw = path.read_text(encoding="utf-8", errors="ignore").strip()
        if not raw:
            return 0
        rel = str(path.relative_to(root)).replace("\\", "/")
        suffix = path.suffix.lower()
        if suffix == ".json":
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    count = 0
                    for idx, item in enumerate(parsed):
                        if isinstance(item, dict) and ("content" in item or "text" in item or "body" in item):
                            did = str(item.get("id") or item.get("doc_id") or f"{rel}#{idx}")
                            title = str(item.get("title") or did)
                            content = str(item.get("content") or item.get("text") or item.get("body") or "")
                            self._index_doc(KnowledgeDoc(doc_id=did, title=title, content=content, source=str(path)))
                            count += 1
                    if count > 0:
                        return count
            except Exception:
                pass
        elif suffix == ".jsonl":
            count = 0
            for idx, line in enumerate(raw.splitlines()):
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                    if isinstance(item, dict):
                        did = str(item.get("id") or item.get("doc_id") or f"{rel}#{idx}")
                        title = str(item.get("title") or did)
                        content = str(item.get("content") or item.get("text") or item.get("body") or json.dumps(item, ensure_ascii=False))
                        self._index_doc(KnowledgeDoc(doc_id=did, title=title, content=content, source=str(path)))
                        count += 1
                except Exception:
                    continue
            if count > 0:
                return count

        h1 = re.search(r"^#\s+(.+)$", raw, re.MULTILINE)
        title = h1.group(1).strip() if h1 else path.stem
        self._index_doc(KnowledgeDoc(doc_id=rel, title=title, content=raw, source=str(path)))
        return 1

    def _index_doc(self, doc: KnowledgeDoc) -> None:
        self._docs[doc.doc_id] = doc
        tokens = _tokenize(f"{doc.title} {doc.title} {doc.content}")
        self._doc_tf[doc.doc_id] = Counter(tokens)
        self._doc_len[doc.doc_id] = max(1, len(tokens))

    def _recompute_stats(self) -> None:
        self._df = Counter()
        for tf in self._doc_tf.values():
            for tok in tf.keys():
                self._df[tok] += 1
        total_len = sum(self._doc_len.values())
        self._avg_len = (total_len / len(self._docs)) if self._docs else 1.0

    def search(self, query: str, top_k: int = 5) -> dict[str, Any]:
        """Search knowledge base documents by relevance (BM25 local or custom RAG)."""
        if self._custom_search is not None:
            raw = self._custom_search(query, top_k=top_k) if _accepts_kwarg(self._custom_search, "top_k") else self._custom_search(query)
            if isinstance(raw, dict):
                return raw
            return {"query": query, "results": raw}

        q_tokens = _tokenize(query)
        if not q_tokens or not self._docs:
            return {"query": query, "total_docs": len(self._docs), "results": []}

        n_docs = len(self._docs)
        k1 = 1.5
        b = 0.75
        scored: list[tuple[float, KnowledgeDoc]] = []
        for did, doc in self._docs.items():
            tf = self._doc_tf[did]
            dl = self._doc_len[did]
            score = 0.0
            for tok in q_tokens:
                freq = tf.get(tok, 0)
                if freq <= 0:
                    continue
                df = self._df.get(tok, 1)
                idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
                score += idf * ((freq * (k1 + 1.0)) / (freq + k1 * (1.0 - b + b * dl / self._avg_len)))
            if score > 0:
                scored.append((score, doc))

        scored.sort(key=lambda item: item[0], reverse=True)
        results = []
        for score, doc in scored[: max(1, int(top_k))]:
            snippet = _extract_snippet(doc.content, query, max_chars=260)
            results.append({
                "doc_id": doc.doc_id,
                "title": doc.title,
                "score": round(score, 4),
                "snippet": snippet,
            })
        return {"query": query, "total_docs": n_docs, "results": results}

    def grep(self, pattern: str, max_hits: int = 10) -> dict[str, Any]:
        """Search exact keyword or regex clauses across all knowledge documents."""
        if self._custom_grep is not None:
            raw = self._custom_grep(pattern, max_hits=max_hits) if _accepts_kwarg(self._custom_grep, "max_hits") else self._custom_grep(pattern)
            return raw if isinstance(raw, dict) else {"pattern": pattern, "hits": raw}

        try:
            rx = re.compile(pattern, re.IGNORECASE)
        except re.error:
            rx = re.compile(re.escape(pattern), re.IGNORECASE)

        hits: list[dict[str, Any]] = []
        for doc in self._docs.values():
            for lineno, line in enumerate(doc.content.splitlines(), start=1):
                if rx.search(line):
                    hits.append({
                        "doc_id": doc.doc_id,
                        "title": doc.title,
                        "line": lineno,
                        "match": line.strip()[:260],
                    })
                    if len(hits) >= max(1, int(max_hits)):
                        return {"pattern": pattern, "hits": hits}
        return {"pattern": pattern, "hits": hits}

    def read(self, doc_id: str) -> dict[str, Any]:
        """Read full content of a knowledge document by `doc_id`."""
        if self._custom_read is not None:
            raw = self._custom_read(doc_id)
            return raw if isinstance(raw, dict) else {"doc_id": doc_id, "content": str(raw)}

        doc = self._docs.get(doc_id)
        if doc is None:
            # Fuzzy suffix match (e.g. passing filename without subdir)
            for candidate in self._docs.values():
                if candidate.doc_id.endswith(doc_id) or candidate.title.lower() == doc_id.lower():
                    doc = candidate
                    break
        if doc is None:
            return {"error": f'Document "{doc_id}" not found.', "available_sample": list(self._docs.keys())[:10]}
        return {
            "doc_id": doc.doc_id,
            "title": doc.title,
            "content": doc.content,
        }

    def as_tools(self) -> list[Callable[..., Any]]:
        """Expose this Knowledge Base as standard read-only Pawly tools."""
        kb = self
        prefix = self.prefix

        def _search(query: str, top_k: int = 5) -> dict[str, Any]:
            return kb.search(query=query, top_k=top_k)

        _search.__name__ = f"{prefix}_search"
        _search.__doc__ = f"Search the knowledge base ({kb.doc_count} docs) by semantic/keyword relevance and return top matching doc_ids and snippets."
        _search.__pawly_skill__ = {  # type: ignore[attr-defined]
            "name": _search.__name__,
            "description": _search.__doc__,
            "operation": "read",
            "requires_handoff": False,
        }

        def _grep(pattern: str, max_hits: int = 10) -> dict[str, Any]:
            return kb.grep(pattern=pattern, max_hits=max_hits)

        _grep.__name__ = f"{prefix}_grep"
        _grep.__doc__ = "Find exact policy terms, numbers, error codes, or regex matches across all knowledge base documents."
        _grep.__pawly_skill__ = {  # type: ignore[attr-defined]
            "name": _grep.__name__,
            "description": _grep.__doc__,
            "operation": "read",
            "requires_handoff": False,
        }

        def _read(doc_id: str) -> dict[str, Any]:
            return kb.read(doc_id=doc_id)

        _read.__name__ = f"{prefix}_read"
        _read.__doc__ = "Read the complete text of a knowledge base document by doc_id (returned from kb_search or kb_grep)."
        _read.__pawly_skill__ = {  # type: ignore[attr-defined]
            "name": _read.__name__,
            "description": _read.__doc__,
            "operation": "read",
            "requires_handoff": False,
        }

        tools: list[Callable[..., Any]] = [_search]
        if self._docs or self._custom_grep is not None:
            tools.append(_grep)
        if self._docs or self._custom_read is not None:
            tools.append(_read)
        return tools


def _accepts_kwarg(fn: Callable[..., Any], kwarg: str) -> bool:
    import inspect
    try:
        sig = inspect.signature(fn)
    except Exception:
        return False
    return kwarg in sig.parameters or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())


def _extract_snippet(content: str, query: str, *, max_chars: int = 260) -> str:
    clean = re.sub(r"\s+", " ", content).strip()
    if len(clean) <= max_chars:
        return clean
    tokens = [t for t in _tokenize(query) if len(t) >= 2]
    low = clean.lower()
    best_pos = 0
    for tok in tokens:
        idx = low.find(tok.lower())
        if idx >= 0:
            best_pos = max(0, idx - 60)
            break
    snippet = clean[best_pos : best_pos + max_chars]
    if best_pos > 0:
        snippet = "..." + snippet
    if best_pos + max_chars < len(clean):
        snippet = snippet + "..."
    return snippet


def build_knowledge(knowledge: Any) -> Knowledge | None:
    """Normalize a path, list of paths/docs, dict, callable, or `Knowledge` instance."""
    if knowledge is None:
        return None
    if isinstance(knowledge, Knowledge):
        return knowledge
    if callable(knowledge):
        return Knowledge(search=knowledge)
    return Knowledge(sources=knowledge)


def knowledge(
    sources: str | Path | Sequence[Any] | Mapping[str, str] | None = None,
    *,
    search: Callable[..., Any] | None = None,
    read: Callable[..., Any] | None = None,
    grep: Callable[..., Any] | None = None,
    doc_count: int | None = None,
    prefix: str = "kb",
) -> Knowledge:
    """Create a local or custom-RAG `Knowledge` base for `pawly.register(...)`."""
    return Knowledge(
        sources=sources,
        search=search,
        read=read,
        grep=grep,
        doc_count=doc_count,
        prefix=prefix,
    )


__all__ = ["Knowledge", "KnowledgeDoc", "build_knowledge", "knowledge"]
