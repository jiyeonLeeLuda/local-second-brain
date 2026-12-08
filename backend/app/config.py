"""Runtime settings, read from environment variables or a .env file.

Machine-specific values (DB URL, model server address, notes folder) live only in
the environment so the same code runs on the MacBook (demo data) and the Mac mini
(real notes) without changes.
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(REPO_DIR / ".env", BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Storage
    database_url: str = "postgresql+psycopg://localhost:5432/lsb_dev"
    notes_dir: Path = REPO_DIR / "demo-data"
    # Optional per-source folders, relative to notes_dir (or absolute), e.g. an Obsidian
    # vault: SOURCE_DIRS='{"journal": "<morning-page-folder>", "study": "<notes-folder>"}'.
    # Sources not listed default to notes_dir/<source_type>.
    source_dirs: dict[str, str] = {}

    # OpenAI-compatible model server (Lemonade, llama-server, Ollama, LM Studio ...)
    llm_base_url: str = "http://localhost:13305/api/v1"
    llm_api_key: str = "local"
    llm_model: str = "Qwen3.5-9B-GGUF"
    # Three answers in one call take 60-120 s on the Mac mini; queued calls wait longer.
    llm_timeout_s: float = 300.0
    llm_disable_thinking: bool = True
    # Three JSON answers run past typical server defaults (a run was cut mid-string on 2026-12-07).
    llm_max_tokens: int = 3000

    # Embeddings. "openai" calls EMBED_BASE_URL/embeddings; "hash" is an offline,
    # deterministic lexical embedder used for tests and for running without a model server.
    embed_provider: Literal["openai", "hash"] = "openai"
    embed_base_url: str = "http://localhost:13305/api/v1"
    embed_api_key: str = "local"
    embed_model: str = "Qwen3-Embedding-0.6B-GGUF"
    embed_dim: int = 1024
    embed_batch_size: int = 32
    # Prepended to search queries only (not to stored passages). Qwen3-Embedding is trained
    # with this query format; it lifted MRR 0.817 -> 0.900 on the demo eval set.
    # Set to an empty string for embedding models that don't use instructions.
    embed_query_instruction: str = (
        "Instruct: Given a question, retrieve passages from personal study notes "
        "that answer it\nQuery: "
    )

    # Chunking
    chunk_max_chars: int = 1200
    chunk_min_chars: int = 40

    # Journal is chunked per sentence (plan §9-1); shorter fragments are dropped.
    journal_min_sentence_chars: int = 12

    # Retrieval
    search_top_k: int = 5

    # Mode 1 "오늘의 연결" (plan §9-2). Percentiles are ranks within the candidate pool.
    connection_bridge_band: tuple[float, float] = (0.55, 0.85)  # where the bridge B may sit
    connection_far_max_percentile: float = 0.40  # the surprise C must be this far from A
    connection_bridge_tries: int = 6  # bridges sampled per request (one DB query each)
    connection_dedup_score: float = 0.95  # above this a candidate is the same sentence
    connection_hub_penalty: float = 0.02  # score penalty per previous exposure
    connection_max_input_sentences: int = 40
    connection_temperature: float = 0.8
    # answers per request; the UI asks for one and adds more with 더 뽑기 (user's decision 2026-12-08)
    connection_answers: int = 1
    connection_near_k: int = 10  # nearest sentences offered for 모순 / 가정
    # 되풀이되는 생각 (app/patterns.py, plan §9-2 2026-12-08)
    pattern_pool_k: int = 40  # nearest past sentences considered
    pattern_link_percentile: float = 0.85  # pair similarity rank needed to join a group
    pattern_min_days: int = 2  # a group must appear on this many different days
    pattern_max: int = 3  # groups shown to the model
    pattern_sentences: int = 3  # representative sentences per group
    connection_near_per_entry: int = 2  # at most this many of them from one day
    connection_concern_max_chars: int = 2000  # the concern text given to the model

    # Web
    cors_origins: list[str] = ["http://localhost:3000"]

    def source_root(self, source_type: str) -> Path:
        configured = self.source_dirs.get(source_type)
        if not configured:
            return self.notes_dir / source_type
        path = Path(configured).expanduser()
        return path if path.is_absolute() else self.notes_dir / path


@lru_cache
def get_settings() -> Settings:
    return Settings()
