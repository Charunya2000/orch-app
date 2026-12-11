"""
Azure OpenAI embeddings using Ada-002 model.
Cached embeddings for performance.
"""

import hashlib
from typing import List

from openai import AzureOpenAI

from .config import get_config
from .database import get_db


class EmbeddingEngine:
    """Generate and cache embeddings using Ada-002."""

    def __init__(self):
        """Initialize Azure OpenAI client."""
        config = get_config()
        self.client = AzureOpenAI(
            api_key=config.OPENAI_API_KEY,
            api_version=config.OPENAI_API_VERSION,
            azure_endpoint=config.OPENAI_API_BASE,
        )
        self.model = config.OPENAI_EMBEDDING_MODEL
        self.dimension = config.OPENAI_EMBEDDING_DIMENSION

    def embed_text(self, text: str) -> List[float]:
        """
        Generate embedding for text (with caching).

        Args:
            text: Text to embed

        Returns:
            Embedding vector (1536 dimensions for Ada-002)
        """
        if not text or not text.strip():
            # Return zero vector for empty text
            return [0.0] * self.dimension

        # Check cache first
        text_hash = self._hash_text(text)
        db = get_db()
        cached = db.get_cached_embedding(text_hash)
        if cached:
            return cached

        # Generate new embedding
        response = self.client.embeddings.create(
            input=text,
            model=self.model,
        )

        embedding = response.data[0].embedding

        # Cache for reuse
        db.cache_embedding(text_hash, embedding)

        return embedding

    def embed_multiple(self, texts: List[str]) -> List[List[float]]:
        """
        Generate embeddings for multiple texts.

        Args:
            texts: List of texts to embed

        Returns:
            List of embedding vectors
        """
        embeddings = []
        for text in texts:
            embeddings.append(self.embed_text(text))
        return embeddings

    def cosine_similarity(self, vec1: List[float], vec2: List[float]) -> float:
        """
        Calculate cosine similarity between two vectors.

        Args:
            vec1: First embedding vector
            vec2: Second embedding vector

        Returns:
            Similarity score (0-1)
        """
        import math

        if not vec1 or not vec2:
            return 0.0

        # Dot product
        dot_product = sum(a * b for a, b in zip(vec1, vec2))

        # Magnitudes
        mag1 = math.sqrt(sum(a * a for a in vec1))
        mag2 = math.sqrt(sum(b * b for b in vec2))

        if mag1 == 0 or mag2 == 0:
            return 0.0

        # Cosine similarity
        similarity = dot_product / (mag1 * mag2)

        # Clamp to 0-1 range
        return max(0.0, min(1.0, similarity))

    @staticmethod
    def _hash_text(text: str) -> str:
        """
        Create hash of text for cache key.

        Args:
            text: Text to hash

        Returns:
            SHA256 hash
        """
        return hashlib.sha256(text.encode()).hexdigest()


def get_embedder() -> EmbeddingEngine:
    """Get singleton embedder instance."""
    if not hasattr(get_embedder, "_instance"):
        get_embedder._instance = EmbeddingEngine()
    return get_embedder._instance
