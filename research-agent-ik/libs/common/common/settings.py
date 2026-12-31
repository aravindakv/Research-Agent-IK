"""Settings shared by all services, read from environment variables (.env in Docker Compose)."""
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    service_name: str = "service"
    database_url: str = "postgresql://ra:ra@localhost:5432/research"
    redis_url: str = "redis://localhost:6379/0"
    jwt_secret: str = "dev-secret-change-me"
    admin_token: str = "dev-admin"
    debug_responses: bool = False

    # LLM
    llm_provider: str = "fake"                 # fake | claude-plan | anthropic | openai | ollama
    embed_provider: str = ""                   # empty = follows llm_provider: hash | openai | ollama | fastembed
    embed_model: str = ""                      # empty = the embed provider's default
    embed_dims: int = 1536                     # size of the vector columns; smaller vectors are zero-padded
    ollama_url: str = "http://localhost:11434"
    anthropic_api_key: str = ""

    # Claude subscription through Claude Code on the host (LLM_PROVIDER=claude-plan)
    claude_plan_owner: str = ""                # "tenant:user", the only person the subscription may answer
    claude_models: str = "claude-haiku-5-5,claude-sonnet-5-6"
    bridge_key: str = ""                       # the host bridge's key for /v1/bridge/* on the gateway

    # time limits for one research run (Claude Code needs more than the API: a process starts per call)
    run_deadline_s: float = 0                  # 0 = 45 s, or 150 s with claude-plan
    llm_call_timeout_s: float = 0              # 0 = 20 s, or 90 s with claude-plan

    # service URLs
    orchestrator_url: str = "http://orchestrator:8100"
    retrieval_url: str = "http://retrieval:8200"
    tools_url: str = "http://tools:8300"
    ingestion_url: str = "http://ingestion:8400"
    websearch_url: str = "http://websearch:8500"
    gateway_url: str = "http://gateway:8000"

    # corpus and web
    corpus_root: str = "/data/research-data"
    web_provider: str = "fixture"              # tavily | fixture
    tavily_api_key: str = ""
    web_fixtures: str = "/app/tests/fixtures/web"

    # breaker defaults
    breaker_fails: int = 5
    breaker_window_s: int = 30
    breaker_cooldown_s: int = 20


    @property
    def claude(self) -> bool:
        return self.llm_provider in ("claude-plan", "anthropic")

    def deadline(self) -> float:
        return self.run_deadline_s or (150.0 if self.llm_provider == "claude-plan" else 45.0)

    def max_tokens(self) -> int:
        return 80_000 if self.llm_provider == "claude-plan" else 40_000     # per question; Claude plans in more rounds

    def call_timeout(self) -> float:
        return self.llm_call_timeout_s or (90.0 if self.llm_provider == "claude-plan" else 20.0)


settings = Settings()