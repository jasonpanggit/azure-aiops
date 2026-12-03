from operations.knowledge_chunks import chunk_knowledge_document


def test_chunking_preserves_paragraph_boundaries_and_long_paragraphs():
    first = "a" * 1998
    long_paragraph = "é" * 2100
    assert chunk_knowledge_document(f"{first}\n\nlast\n\n{long_paragraph}") == [
        first,
        "last",
        long_paragraph,
    ]


def test_chunking_retains_ingestion_fallback_for_empty_input():
    assert chunk_knowledge_document("") == [""]
    assert chunk_knowledge_document("   ") == ["   "]
