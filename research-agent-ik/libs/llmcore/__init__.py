"""llmcore: reference implementation of LLM control, grounding and RAG for research-agent-ik.

Companion code for the doc "research-agent-ik - LLM control, grounding and RAG".
"""
from .acl import User, can_see
from .budget import Budget, BudgetExceeded, Limits
from .llm import LLM
from .pipeline import Answer, Pipeline, SourceDown
from .providers import FakeProvider, HashEmbedder, OllamaProvider, OpenAIProvider

__all__ = ["User", "can_see", "Budget", "BudgetExceeded", "Limits", "LLM", "Answer", "Pipeline",
           "SourceDown", "FakeProvider", "HashEmbedder", "OllamaProvider", "OpenAIProvider"]