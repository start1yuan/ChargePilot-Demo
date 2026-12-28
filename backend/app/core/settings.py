from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[3]
FEATURE_GROUPS = {
    "delivery": {"evidence_resolver", "response_contract", "queue_notify"},
    "context": {"context_planner", "stable_prefix", "tool_compaction"},
    "cache": {"stable_prefix", "embedding_cache", "retrieval_cache", "vector_sync_cache"},
    "runtime": {
        "fast_path",
        "rule_route",
        "http_pool",
        "stream_coalesce",
        "loop_guard",
        "model_retry",
    },
    "rag": {"embedding_cache", "retrieval_cache", "bm25_cache", "vector_sync_cache", "rag_timeout"},
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT / ".env",
        env_file_encoding="utf-8-sig",
        extra="ignore",
        populate_by_name=True,
    )

    app_env: Literal["local", "test", "production"] = "local"
    service_profile: Literal["business", "full"] = "business"
    recommendation_cost_weight: float = Field(default=0.5, ge=0)
    recommendation_distance_weight: float = Field(default=0.3, ge=0)
    recommendation_power_weight: float = Field(default=0.2, ge=0)
    demo_mode: bool = True
    app_port: int = Field(default=8010, ge=1024, le=65535)
    database_url: SecretStr = SecretStr("sqlite+aiosqlite:///./.runtime/chargepilot.db")
    redis_url: SecretStr = SecretStr("")
    qdrant_url: str = ""
    memory_enabled: bool = True
    rag_enabled: bool = True
    evidence_policy_enabled: bool = True
    context_strategy: Literal["full", "window", "summary", "layered"] = "layered"
    context_history_bytes: int = Field(default=6000, ge=1000, le=30000)
    context_evidence_bytes: int = Field(default=5000, ge=1000, le=20000)
    layered_task_constraints: bool = True
    layered_source_retrieval: bool = True
    layered_select_memory: bool = True
    layered_background_summary: bool = False
    embedding_cpu_model: str = "BAAI/bge-small-zh-v1.5"
    embedding_cpu_revision: str = "46fbe35fd4374a00fee7de77dfddaeb6dd6a2c59"
    embedding_cpu_path: str = str(ROOT / ".cache/embeddings/bge-small-zh")
    vector_backend: Literal["local", "server", "disabled"] = "local"
    rag_retrieval_mode: Literal["bm25", "dense", "hybrid"] = "hybrid"
    cors_origins: list[str] = ["http://127.0.0.1:5180", "http://localhost:5180"]
    llm_base_url: str = "https://api.deepseek.com"
    llm_api_key: SecretStr = Field(
        default=SecretStr(""), validation_alias=AliasChoices("LLM_API_KEY", "DEEPSEEK_API_KEY")
    )
    llm_model: str = "deepseek-flash"
    llm_reasoning_model: str = "deepseek-v4-pro"
    llm_thinking: bool = False
    llm_reasoning_effort: Literal["low", "high", "max"] = "low"
    llm_max_output_tokens: int = Field(default=512, ge=64, le=8192)
    agent_max_output_tokens: int = Field(default=1536, ge=128, le=8192)
    agent_worker_mode: Literal["embedded", "external", "disabled"] = "embedded"
    agent_lease_seconds: float = Field(default=30, ge=2, le=120)
    agent_poll_seconds: float = Field(default=0.25, ge=0.05, le=5)
    harness_metrics_enabled: bool = True
    harness_profile: Literal["baseline", "context", "cache", "runtime", "rag", "full"] = "baseline"
    harness_features: dict[str, bool] = Field(default_factory=dict)
    harness_input_budgets: dict[str, int] = Field(
        default_factory=lambda: {
            "simple": 20000,
            "standard": 24000,
            "complex": 28000,
        }
    )
    harness_output_budgets: dict[str, int] = Field(
        default_factory=lambda: {
            "simple": 512,
            "standard": 1024,
            "complex": 1536,
        }
    )
    harness_tool_result_bytes: int = Field(default=4096, ge=1000, le=16384)
    harness_cache_entries: int = Field(default=128, ge=1, le=2048)
    harness_cache_bytes: int = Field(default=8388608, ge=1024, le=67108864)
    harness_cache_ttl_seconds: float = Field(default=300, gt=0, le=3600)
    harness_model_concurrency: int = Field(default=2, ge=1, le=4)
    harness_stream_check_seconds: float = Field(default=0.1, ge=0, le=0.5)
    harness_model_retries: int = Field(default=1, ge=0, le=2)
    harness_retry_base_seconds: float = Field(default=0.25, ge=0, le=2)
    harness_rag_timeout_seconds: float = Field(default=5, gt=0, le=30)
    harness_loop_repeats: int = Field(default=3, ge=2, le=10)
    llm_authorization_id: str = ""
    llm_budget_state_path: str = ""
    llm_cached_input_usd_per_million: Decimal = Field(default=Decimal("0.006"), ge=0)
    llm_reasoning_cached_input_usd_per_million: Decimal = Field(default=Decimal("0.044"), ge=0)
    llm_timeout_seconds: float = Field(default=45, gt=0, le=90)
    run_max_steps: int = Field(default=8, ge=1, le=30)
    run_max_tool_calls: int = Field(default=20, ge=1, le=100)
    token_budget: int = Field(default=30000, ge=1000)
    run_timeout_seconds: float = Field(default=90, gt=0, le=600)
    run_cost_budget_usd: Decimal = Field(default=Decimal("0.15"), gt=0)
    probe_max_calls: int = Field(default=24, ge=1, le=50)
    probe_token_budget: int = Field(default=100000, ge=1000)
    probe_cost_budget_usd: Decimal = Field(default=Decimal("0.50"), gt=0)
    llm_input_usd_per_million: Decimal = Field(default=Decimal("0.30"), ge=0)
    llm_output_usd_per_million: Decimal = Field(default=Decimal("1.20"), ge=0)
    llm_reasoning_input_usd_per_million: Decimal = Field(default=Decimal("1.32"), ge=0)
    llm_reasoning_output_usd_per_million: Decimal = Field(default=Decimal("3.96"), ge=0)
    jwt_secret: SecretStr = SecretStr("")
    embedding_base_url: str = ""
    embedding_api_key: SecretStr = SecretStr("")
    embedding_model: str = ""
    rerank_base_url: str = ""
    rerank_api_key: SecretStr = SecretStr("")
    rerank_model: str = ""

    @model_validator(mode="after")
    def production_storage(self):
        unknown = self.harness_features.keys() - set().union(*FEATURE_GROUPS.values())
        if unknown:
            raise ValueError("Unknown harness feature")
        for level in ("simple", "standard", "complex"):
            if (
                self.harness_input_budgets.get(level, 0) < 1000
                or not 128 <= self.harness_output_budgets.get(level, 0) <= 8192
            ):
                raise ValueError("Invalid harness component budget")
        if self.app_env == "production":
            if not self.database_url.get_secret_value().startswith("postgresql+psycopg://"):
                raise ValueError("production requires PostgreSQL/psycopg")
            if self.service_profile == "full" and (
                not self.redis_url.get_secret_value() or not self.qdrant_url
            ):
                raise ValueError("production requires Redis and Qdrant")
        return self

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_api_key.get_secret_value().strip())

    def feature(self, name):
        enabled = (
            set().union(*FEATURE_GROUPS.values())
            if self.harness_profile == "full"
            else FEATURE_GROUPS.get(self.harness_profile, set())
        )
        return self.harness_features.get(name, name in enabled)
