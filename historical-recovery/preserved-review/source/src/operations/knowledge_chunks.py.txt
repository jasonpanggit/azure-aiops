"""Shared chunking for Foundry knowledge indexing and verification."""

import re

CHUNK_SIZE = 2000


def chunk_knowledge_document(text: str) -> list[str]:
    """Split a document exactly as the knowledge index ingestion does."""
    paragraphs = re.split(r"\n\s*\n", text)
    chunks: list[str] = []
    current = ""
    for paragraph in paragraphs:
        if len(current) + len(paragraph) + 2 > CHUNK_SIZE and current:
            chunks.append(current.strip())
            current = paragraph
        else:
            current = f"{current}\n\n{paragraph}" if current else paragraph
    if current.strip():
        chunks.append(current.strip())
    return chunks or [text]
