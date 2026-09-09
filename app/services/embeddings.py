from functools import lru_cache
import numpy as np

# fastembed runs a small ONNX embedding model locally — no API key, no external
# calls per-request. The model is downloaded once (cached in the image if you
# add the Dockerfile RUN step; otherwise on first use) and then runs on CPU.
from fastembed import TextEmbedding

MODEL_NAME = "BAAI/bge-small-en-v1.5"  # 384-dim, ~130MB, good default for short support content


@lru_cache
def _model() -> TextEmbedding:
    return TextEmbedding(model_name=MODEL_NAME)


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Embeds a batch of texts. Returns one vector per input, same order."""
    if not texts:
        return []
    vectors = list(_model().embed(texts))
    return [v.tolist() for v in vectors]


def embed_query(text: str) -> list[float]:
    return embed_texts([text])[0]


def cosine_similarity(a: list[float], b: list[float]) -> float:
    a_arr, b_arr = np.array(a), np.array(b)
    denom = (np.linalg.norm(a_arr) * np.linalg.norm(b_arr))
    if denom == 0:
        return 0.0
    return float(np.dot(a_arr, b_arr) / denom)
