"""Pure Knowledge Base registration & manifest helper (`pawly.knowledge`) — zero local engine.

Registers local policy documents, folders, inline doc descriptors, or external RAG
connectors into `.pawly/registry.json` so Pawly Cloud knows which knowledge sources
are available for your agent. Source document contents stay local unless explicitly
connected via your own retrieval handler.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .local_registry import LocalSkillParam, LocalSkillRecord, _now_iso, _slug_name

DEFAULT_KNOWLEDGE_EXTENSIONS: tuple[str, ...] = (".md", ".txt", ".json", ".csv", ".yaml", ".yml")


@dataclass(slots=True)
class KnowledgeDocMeta:
    """Lightweight metadata descriptor for a registered knowledge document."""

    doc_id: str
    title: str
    source_path: str = ""
    size_bytes: int = 0
    content_hash: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class KnowledgeSource:
    """Registered knowledge base descriptor attached to a PawlyApp."""

    name: str
    description: str = ""
    docs: list[KnowledgeDocMeta] = field(default_factory=list)
    connector: dict[str, Any] | None = None
    retriever: Callable[..., Any] | None = None

    @property
    def doc_count(self) -> int:
        return len(self.docs)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "doc_count": len(self.docs),
            "docs": [d.to_dict() for d in self.docs],
            "connector": self.connector,
            "has_retriever": self.retriever is not None,
        }

    def to_registry_records(self) -> list[LocalSkillRecord]:
        """Convert registered docs / connector into schema-only registry records for Pawly Cloud."""
        records: list[LocalSkillRecord] = []
        ts = _now_iso()
        if self.connector is not None or self.retriever is not None:
            slug = _slug_name(f"kb_{self.name}")
            desc = self.description or f"Query registered knowledge base '{self.name}'."
            records.append(
                LocalSkillRecord(
                    skill_id=f"local:kb:{slug}",
                    name=slug,
                    label=f"Knowledge: {self.name}",
                    format="knowledge_doc",
                    domain="Documents",
                    operation="knowledge",
                    risk_level="low",
                    requires_handoff=False,
                    handoff_reason=None,
                    description=desc,
                    parameters=[
                        LocalSkillParam(name="query", type="string", required=True, description="Search query"),
                    ],
                    source_path=str((self.connector or {}).get("endpoint") or ""),
                    content_hash=sha256(f"{slug}:{desc}".encode("utf-8")).hexdigest()[:16],
                    registered_at=ts,
                )
            )
        for doc in self.docs:
            slug = _slug_name(f"kb_{doc.doc_id}")
            desc = f"Registered knowledge document '{doc.title}' ({doc.size_bytes} bytes)."
            records.append(
                LocalSkillRecord(
                    skill_id=f"local:kb:{slug}",
                    name=slug,
                    label=doc.title,
                    format="knowledge_doc",
                    domain="Documents",
                    operation="knowledge",
                    risk_level="low",
                    requires_handoff=False,
                    handoff_reason=None,
                    description=desc,
                    parameters=[
                        LocalSkillParam(name="query", type="string", required=False, description="Lookup topic"),
                    ],
                    source_path=doc.source_path,
                    content_hash=doc.content_hash,
                    registered_at=ts,
                )
            )
        return records


def _extract_title(path: Path, raw_text: str) -> str:
    for line in raw_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            title = stripped.lstrip("#").strip()
            if title:
                return title[:120]
    return path.stem.replace("_", " ").replace("-", " ").strip().title() or path.name


def _scan_path(path: Path, extensions: tuple[str, ...]) -> list[KnowledgeDocMeta]:
    resolved = path.resolve()
    files: list[Path] = []
    if resolved.is_file():
        files = [resolved]
    elif resolved.is_dir():
        files = sorted(
            p for p in resolved.rglob("*")
            if p.is_file() and p.suffix.lower() in extensions and not any(part.startswith(".") for part in p.parts)
        )
    else:
        raise FileNotFoundError(f"Knowledge path does not exist: {path}")

    docs: list[KnowledgeDocMeta] = []
    for fp in files:
        raw_bytes = fp.read_bytes()
        text = raw_bytes.decode("utf-8", errors="ignore")
        doc_id = _slug_name(fp.stem)
        docs.append(
            KnowledgeDocMeta(
                doc_id=doc_id,
                title=_extract_title(fp, text),
                source_path=str(fp),
                size_bytes=len(raw_bytes),
                content_hash=sha256(raw_bytes).hexdigest()[:16],
            )
        )
    return docs


def knowledge(
    source: str | Path | KnowledgeSource | Mapping[str, Any] | Iterable[Any] | Callable[..., Any],
    *,
    name: str = "default",
    description: str = "",
    extensions: tuple[str, ...] = DEFAULT_KNOWLEDGE_EXTENSIONS,
) -> KnowledgeSource:
    """Register a local knowledge folder, document file, inline doc list, or custom RAG connector.

    Examples:
        kb = pawly.knowledge("./policies")
        kb = pawly.knowledge(["./docs/refund_policy.md", "./docs/shipping_policy.md"])
        kb = pawly.knowledge({"type": "rag", "endpoint": "https://rag.internal/search"}, name="internal_kb")
    """
    if isinstance(source, KnowledgeSource):
        return source
    if callable(source):
        return KnowledgeSource(
            name=name,
            description=description or (source.__doc__ or f"Custom knowledge retriever '{name}'").strip().splitlines()[0],
            retriever=source,
        )
    if isinstance(source, Mapping):
        if "content" in source or "text" in source:
            raw = str(source.get("content") or source.get("text") or "")
            doc_id = _slug_name(str(source.get("id") or source.get("doc_id") or source.get("title") or name))
            title = str(source.get("title") or doc_id)
            doc = KnowledgeDocMeta(
                doc_id=doc_id,
                title=title,
                size_bytes=len(raw.encode("utf-8")),
                content_hash=sha256(raw.encode("utf-8")).hexdigest()[:16],
                metadata={k: v for k, v in source.items() if k not in {"content", "text"}},
            )
            return KnowledgeSource(name=name, description=description, docs=[doc])
        return KnowledgeSource(
            name=str(source.get("name") or name),
            description=str(source.get("description") or description),
            connector=dict(source),
        )
    if isinstance(source, (str, Path)):
        return KnowledgeSource(
            name=name,
            description=description,
            docs=_scan_path(Path(source), extensions),
        )

    docs: list[KnowledgeDocMeta] = []
    for idx, item in enumerate(source):
        if isinstance(item, KnowledgeDocMeta):
            docs.append(item)
        elif isinstance(item, (str, Path)):
            docs.extend(_scan_path(Path(item), extensions))
        elif isinstance(item, Mapping):
            raw = str(item.get("content") or item.get("text") or "")
            doc_id = _slug_name(str(item.get("id") or item.get("doc_id") or item.get("title") or f"doc_{idx + 1}"))
            title = str(item.get("title") or doc_id)
            docs.append(
                KnowledgeDocMeta(
                    doc_id=doc_id,
                    title=title,
                    source_path=str(item.get("source_path") or ""),
                    size_bytes=len(raw.encode("utf-8")),
                    content_hash=sha256(raw.encode("utf-8")).hexdigest()[:16],
                    metadata={k: v for k, v in item.items() if k not in {"content", "text"}},
                )
            )
    return KnowledgeSource(name=name, description=description, docs=docs)


__all__ = [
    "DEFAULT_KNOWLEDGE_EXTENSIONS",
    "KnowledgeDocMeta",
    "KnowledgeSource",
    "knowledge",
]
