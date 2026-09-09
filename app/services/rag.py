import json

from sqlalchemy.orm import Session

from app.models.db_models import Client, KnowledgeChunk
from app.services import embeddings

CHUNK_SIZE = 800  # characters — small enough for precise retrieval, big enough for context
CHUNK_OVERLAP = 100
TOP_K = 4  # how many chunks to hand the model per search


def chunk_text(text: str, chunk_size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    """Simple sliding-window chunker. Splits on paragraph boundaries where possible."""
    text = text.strip()
    if len(text) <= chunk_size:
        return [text] if text else []

    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    chunks: list[str] = []
    current = ""
    for para in paragraphs:
        if len(current) + len(para) + 2 <= chunk_size:
            current = f"{current}\n\n{para}" if current else para
        else:
            if current:
                chunks.append(current)
            # a single paragraph longer than chunk_size gets hard-split with overlap
            if len(para) > chunk_size:
                start = 0
                while start < len(para):
                    chunks.append(para[start : start + chunk_size])
                    start += chunk_size - overlap
                current = ""
            else:
                current = para
    if current:
        chunks.append(current)
    return chunks


def ingest_document(db: Session, client: Client, content: str, source: str = "") -> int:
    """Chunks, embeds, and stores one document. Returns the number of chunks created."""
    chunks = chunk_text(content)
    if not chunks:
        return 0

    vectors = embeddings.embed_texts(chunks)
    for chunk, vector in zip(chunks, vectors):
        db.add(
            KnowledgeChunk(
                client_fk=client.id,
                source=source,
                content=chunk,
                embedding=json.dumps(vector),
            )
        )
    db.commit()
    return len(chunks)


def clear_knowledge(db: Session, client: Client, source: str | None = None) -> int:
    """Deletes all chunks for a client, or just those from one `source` if given."""
    query = db.query(KnowledgeChunk).filter(KnowledgeChunk.client_fk == client.id)
    if source:
        query = query.filter(KnowledgeChunk.source == source)
    count = query.delete()
    db.commit()
    return count


def retrieve(db: Session, client: Client, query: str, top_k: int = TOP_K) -> list[dict]:
    """
    Brute-force cosine similarity search over this client's chunks. Fine for
    knowledge bases up to a few thousand chunks; swap for a proper vector
    index (pgvector, a hosted vector DB, etc.) if it grows past that.
    """
    rows = db.query(KnowledgeChunk).filter(KnowledgeChunk.client_fk == client.id).all()
    if not rows:
        return []

    query_vector = embeddings.embed_query(query)
    scored = [
        (embeddings.cosine_similarity(query_vector, json.loads(row.embedding)), row)
        for row in rows
    ]
    scored.sort(key=lambda pair: pair[0], reverse=True)

    return [
        {"content": row.content, "source": row.source, "score": round(score, 4)}
        for score, row in scored[:top_k]
    ]


def knowledge_base_size(db: Session, client: Client) -> int:
    return db.query(KnowledgeChunk).filter(KnowledgeChunk.client_fk == client.id).count()


def extract_pdf_text(file_bytes: bytes) -> str:
    """Pulls plain text out of a PDF for ingestion. Skips pages that fail to extract rather than aborting."""
    import io
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(file_bytes))
    pages = []
    for page in reader.pages:
        try:
            text = page.extract_text() or ""
        except Exception:
            text = ""
        if text.strip():
            pages.append(text)
    return "\n\n".join(pages)
