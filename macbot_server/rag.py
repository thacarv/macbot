from __future__ import annotations

from collections import OrderedDict
import re
from typing import Any
import httpx
import numpy as np

import config
from db import MacBotDB

HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")


def _split_block_clean(text: str, max_chars: int = 520) -> list[str]:
    """Divide um bloco grande dentro da mesma secao sem sobreposicao redundante."""
    clean = re.sub(r"\n{3,}", "\n\n", text.strip())
    if not clean:
        return []
    if len(clean) <= max_chars:
        return [clean]

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", clean) if p.strip()]
    chunks: list[str] = []
    current = ""

    for para in paragraphs:
        if len(para) > max_chars:
            sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", para) if s.strip()]
            for sent in sentences:
                if len(current) + len(sent) + 1 <= max_chars:
                    current = f"{current} {sent}".strip()
                else:
                    if current:
                        chunks.append(current)
                    current = sent
        else:
            if len(current) + len(para) + 2 <= max_chars:
                current = f"{current}\n\n{para}".strip()
            else:
                if current:
                    chunks.append(current)
                current = para

    if current:
        chunks.append(current)
    return chunks


def parse_markdown_sections(markdown_text: str, default_section: str = "Visao Geral") -> list[tuple[str, str]]:
    """Extrai pares (section_path, corpo_limpo) respeitando a hierarquia de titulos Markdown."""
    sections: list[tuple[str, str]] = []
    stack: list[tuple[int, str]] = []
    buffer: list[str] = []

    def flush() -> None:
        body = "\n".join(buffer).strip()
        buffer.clear()
        if not body:
            return
        path = " > ".join(title for _, title in stack) if stack else default_section
        sections.append((path, body))

    for raw_line in markdown_text.splitlines():
        match = HEADING_RE.match(raw_line.strip())
        if match:
            flush()
            level = len(match.group(1))
            heading_text = re.sub(r"[`*_]+", "", match.group(2)).strip()
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, heading_text))
        else:
            buffer.append(raw_line)

    flush()
    return sections


def chunk_by_sections(
    dossier_md: str,
    spoken_text: str = "",
    max_chars: int = 520,
) -> list[dict[str, str]]:
    """
    Fatia o dossie respeitando secoes Markdown (nunca mistura duas secoes no mesmo chunk).
    Indexa apenas o dossie tecnico (evitando autoduplicacao com a fala resumida); usa spoken_text
    somente como fallback caso o dossie esteja vazio.
    """
    chunk_items: list[dict[str, str]] = []

    for section_path, body in parse_markdown_sections(dossier_md):
        for piece in _split_block_clean(body, max_chars=max_chars):
            chunk_items.append({"section_path": section_path, "content": piece})

    if not chunk_items and spoken_text.strip():
        for piece in _split_block_clean(spoken_text.strip(), max_chars=max_chars):
            chunk_items.append(
                {"section_path": "Explicacao Falada (Feynman)", "content": piece}
            )

    return chunk_items


def _normalize(vec: list[float] | np.ndarray) -> np.ndarray:
    arr = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    if norm > 1e-8:
        arr = arr / norm
    return arr


async def embed_texts(
    texts: list[str],
    prefix: str = "search_document: ",
) -> list[np.ndarray | None]:
    """Gera embeddings normalizados usando nomic-embed-text com prefixo oficial de tarefa."""
    if not texts:
        return []

    prefixed = [f"{prefix}{t}" if prefix else t for t in texts]

    async with httpx.AsyncClient(timeout=45.0) as client:
        try:
            resp = await client.post(
                f"{config.OLLAMA_URL}/api/embed",
                json={"model": config.OLLAMA_EMBED_MODEL, "input": prefixed},
            )
            if resp.status_code == 200:
                embs = resp.json().get("embeddings", [])
                if len(embs) == len(prefixed):
                    return [_normalize(e) for e in embs]
        except Exception as exc:
            print(f"[RAG] Aviso em /api/embed: {exc}")

        results: list[np.ndarray | None] = []
        for item in prefixed:
            try:
                resp = await client.post(
                    f"{config.OLLAMA_URL}/api/embeddings",
                    json={"model": config.OLLAMA_EMBED_MODEL, "prompt": item},
                )
                resp.raise_for_status()
                vec = resp.json().get("embedding")
                results.append(_normalize(vec) if vec else None)
            except Exception as exc:
                print(f"[RAG] Falha ao gerar embedding: {exc}")
                results.append(None)
        return results


async def index_study(
    db: MacBotDB,
    *,
    study_id: int,
    title: str,
    area: str,
    dossier_md: str,
    spoken_text: str,
) -> int:
    """
    Contextual Header Chunking:
    - O vetor recebe o cabecalho hierarquico completo (area + titulo + secao) para busca precisa.
    - O banco salva 'content' limpo e 'section_path' separado para nao duplicar tokens no LLM.
    """
    chunk_items = chunk_by_sections(dossier_md, spoken_text)
    embedding_inputs = [
        f"Area: {area} | Estudo: {title} | Secao: {c['section_path']}\n{c['content']}"
        for c in chunk_items
    ]
    embeddings = await embed_texts(embedding_inputs, prefix="search_document: ")
    db.save_study_chunks(study_id, chunk_items, embeddings)
    valid = sum(1 for e in embeddings if e is not None)
    print(
        f"[RAG] Estudo #{study_id} '{title}' indexado com Contextual Header Chunking "
        f"({len(chunk_items)} chunks limpos, {valid} vetores)."
    )
    return len(chunk_items)


async def reindex_all_studies(db: MacBotDB) -> int:
    """Reindexa todos os estudos ja salvos no SQLite com o formato Contextual Header."""
    studies = db.get_all_studies()
    total_chunks = 0
    for s in studies:
        total_chunks += await index_study(
            db,
            study_id=int(s["id"]),
            title=str(s["title"]),
            area=str(s["area"]),
            dossier_md=str(s.get("dossier_md", "")),
            spoken_text=str(s.get("spoken_text", "")),
        )
    return total_chunks


def _keyword_score(query: str, text: str) -> float:
    tokens = [t for t in re.findall(r"[a-zA-Z0-9áéíóúâêôãõçÁÉÍÓÚÂÊÔÃÕÇ]{3,}", query.lower())]
    if not tokens:
        return 0.0
    haystack = text.lower()
    hits = sum(1 for t in tokens if t in haystack)
    return hits / float(len(tokens))


async def search_studies(db: MacBotDB, query: str, top_k: int = 4) -> list[dict[str, Any]]:
    """Busca semantica (vetorial com search_query + reforco lexical) nos chunks salvos."""
    rows = db.get_all_chunks()
    if not rows:
        return []

    query_vecs = await embed_texts([query], prefix="search_query: ")
    q_vec = query_vecs[0] if query_vecs else None

    scored: list[tuple[float, dict[str, Any]]] = []
    for row in rows:
        section_path = str(row.get("section_path") or "Geral")
        lexical_haystack = f"{row['title']} {row['area']} {section_path} {row['content']}"
        lex = _keyword_score(query, lexical_haystack)
        sim = 0.0
        blob = row.get("embedding")
        dim = int(row.get("embedding_dim") or 0)
        if q_vec is not None and blob and dim == len(q_vec):
            c_vec = np.frombuffer(blob, dtype=np.float32)
            sim = float(np.dot(q_vec, c_vec))
            score = 0.82 * sim + 0.18 * lex
        else:
            score = lex

        scored.append(
            (
                score,
                {
                    "study_id": int(row["study_id"]),
                    "chunk_index": int(row["chunk_index"]),
                    "area": str(row["area"]),
                    "topic": str(row["topic"]),
                    "title": str(row["title"]),
                    "section_path": section_path,
                    "created_at": str(row["created_at"]),
                    "score": round(score, 4),
                    "content": str(row["content"]),
                },
            )
        )

    scored.sort(key=lambda item: item[0], reverse=True)
    return [item for score, item in scored[:top_k] if score > 0.12]


def format_grouped_rag_context(hits: list[dict[str, Any]]) -> str:
    """
    Agrupa os chunks recuperados por Estudo e Secao (na ordem original do documento),
    evitando repetir o cabecalho em cada chunk e economizando tokens no LLM.
    """
    if not hits:
        return ""

    # Mantem a ordem de relevancia dos estudos, agrupando secoes e ordenando chunks dentro delas
    grouped: OrderedDict[tuple[int, str, str], OrderedDict[str, list[dict[str, Any]]]] = OrderedDict()
    for h in hits:
        study_key = (h["study_id"], h["title"], h["area"])
        if study_key not in grouped:
            grouped[study_key] = OrderedDict()
        sec = h.get("section_path") or "Geral"
        grouped[study_key].setdefault(sec, []).append(h)

    blocks: list[str] = []
    for (study_id, title, area), sections in grouped.items():
        lines = [f"[Estudo #{study_id}: {title} | {area}]"]
        for sec_path, items in sections.items():
            items_sorted = sorted(items, key=lambda x: x["chunk_index"])
            lines.append(f"- Secao: {sec_path}")
            for it in items_sorted:
                lines.append(f"  {it['content']}")
        blocks.append("\n".join(lines))

    return "\n\n".join(blocks)
