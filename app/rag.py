"""런북·과거 장애·정책 문서의 하이브리드 검색(FAISS 의미 검색 + BM25 키워드 검색)."""
import hashlib
import logging
import re
import threading
from dataclasses import dataclass
from pathlib import Path

import faiss
import numpy as np
from langchain_text_splitters import MarkdownHeaderTextSplitter, RecursiveCharacterTextSplitter
from rank_bm25 import BM25Okapi

log = logging.getLogger(__name__)
RRF_K = 60


@dataclass(frozen=True)
class Chunk:
    id: str
    doc_id: str
    title: str
    type: str
    services: str
    section: str
    text: str

    @property
    def searchable(self) -> str:
        return f"{self.title} {self.section} {self.services}\n{self.text}"


def parse_document(raw: str) -> tuple[dict, str]:
    match = re.match(r"---\n(.*?)\n---\n(.*)", raw.replace("\r\n", "\n"), re.S)
    if not match:
        raise ValueError("문서 상단에 메타데이터(---)가 없습니다")
    meta = dict(line.split(": ", 1) for line in match[1].splitlines() if ": " in line)
    return meta, match[2]


def chunk_document(raw: str) -> list[Chunk]:
    meta, body = parse_document(raw)
    sections = MarkdownHeaderTextSplitter([("#", "h1"), ("##", "section")]).split_text(body)
    # 임베딩 모델의 입력 한도(128토큰)에 맞춰 섹션 안에서만 다시 나눈다.
    splitter = RecursiveCharacterTextSplitter(chunk_size=280, chunk_overlap=40, separators=["\n", ". ", " "])
    pieces = [(s.metadata.get("section", "본문"), p) for s in sections for p in splitter.split_text(s.page_content)]
    return [
        Chunk(f"DOC:{meta['id']}#{i}", meta["id"], meta["title"], meta["type"], meta.get("services", ""), section, text)
        for i, (section, text) in enumerate(pieces, 1)
    ]


def tokenize(text: str) -> list[str]:
    """영문·숫자는 단어로, 한글은 2글자 단위로 나눠 조사 변화에 견딘다."""
    tokens: list[str] = []
    for word in re.findall(r"[a-z0-9_]+|[가-힣]+", text.lower()):
        tokens += [word] if word[0] < "가" or len(word) < 2 else [word[i : i + 2] for i in range(len(word) - 1)]
    return tokens


class KnowledgeBase:
    def __init__(self, sources: list[Path], cache_dir: Path, embedding_model: str, embedder=None):
        self.sources = sources
        self.cache_dir = cache_dir
        self.model_name = embedding_model
        self._embedder = embedder
        self._lock = threading.Lock()
        self.semantic = False
        self.reload()

    def _embed(self, texts: list[str]) -> np.ndarray:
        if self._embedder is None:
            from fastembed import TextEmbedding

            self._embedder = TextEmbedding(self.model_name, cache_dir=str(self.cache_dir / "models"))
        vectors = np.asarray(list(self._embedder.embed(texts)), dtype="float32")
        faiss.normalize_L2(vectors)
        return vectors

    def _vectors(self, chunks: list[Chunk]) -> np.ndarray:
        digest = hashlib.sha256((self.model_name + "\0".join(c.searchable for c in chunks)).encode()).hexdigest()[:24]
        path = self.cache_dir / "index" / f"{digest}.npy"
        if path.exists():
            return np.load(path)
        vectors = self._embed([c.searchable for c in chunks])
        path.parent.mkdir(parents=True, exist_ok=True)
        np.save(path, vectors)
        return vectors

    def reload(self) -> None:
        chunks = []
        for source in self.sources:
            for path in sorted(source.glob("*.md")):
                chunks += chunk_document(path.read_text(encoding="utf-8"))
        if not chunks:
            raise RuntimeError("지식 문서가 없습니다")
        bm25 = BM25Okapi([tokenize(c.searchable) for c in chunks])
        index = None
        try:
            vectors = self._vectors(chunks)
            index = faiss.IndexFlatIP(vectors.shape[1])
            index.add(vectors)
        except Exception:
            # 폐쇄망 등에서 모델을 받지 못해도 키워드 검색으로 서비스를 유지한다. 상태는 /health에 표시된다.
            log.exception("임베딩을 사용할 수 없어 BM25 검색만 사용합니다")
        with self._lock:
            self.chunks, self._bm25, self._index, self.semantic = chunks, bm25, index, index is not None

    def search(self, query: str, doc_type: str = "", k: int = 5) -> list[Chunk]:
        with self._lock:
            chunks, bm25, index = self.chunks, self._bm25, self._index
        allowed = {i for i, c in enumerate(chunks) if not doc_type or c.type == doc_type}
        scores = bm25.get_scores(tokenize(query))
        rankings = [[i for i in np.argsort(-scores) if i in allowed and scores[i] > 0]]
        if index is not None:
            _, ids = index.search(self._embed([query]), len(chunks))
            rankings.append([i for i in ids[0] if i in allowed])
        fused: dict[int, float] = {}
        for ranking in rankings:  # Reciprocal Rank Fusion
            for rank, i in enumerate(ranking[:20]):
                fused[int(i)] = fused.get(int(i), 0) + 1 / (RRF_K + rank)
        return [chunks[i] for i in sorted(fused, key=fused.get, reverse=True)[:k]]

    def documents(self) -> list[dict]:
        seen = {c.doc_id: {"id": c.doc_id, "title": c.title, "type": c.type, "services": c.services} for c in self.chunks}
        return list(seen.values())


def format_chunks(chunks: list[Chunk]) -> str:
    if not chunks:
        return "검색 결과가 없습니다."
    return "\n---\n".join(f"[{c.id}] {c.title} > {c.section} ({c.type})\n{c.text}" for c in chunks)
