"""Model-facing contract for the read-only knowledge search tool."""

import logging
from typing import Annotated

from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, ConfigDict, Field

from askit_desk.knowledge import Service, configured_backend, search


class KnowledgeSearchInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True,
                              hide_input_in_errors=True)

    query: Annotated[str, Field(min_length=1, max_length=500, description="IT support issue to search for")]
    service: Service | None = Field(default=None, description="Optional service to restrict matches to")
    top_k: int = Field(default=3, ge=1, le=5, description="Maximum number of excerpts to return")


def build_knowledge_search(article_id: str | None = None) -> BaseTool:
    """Bind any citation restriction in Python, outside the model-facing schema."""
    @tool(args_schema=KnowledgeSearchInput)
    def knowledge_search(query: str, service: Service | None = None, top_k: int = 3) -> dict:
        """Find relevant local IT support articles. Cite returned sources; not_found means no evidence."""
        try:
            backend = configured_backend()
            matches = search(query, backend, service=service, top_k=top_k, article_id=article_id)
        except Exception as exc:
            # Third-party index errors can contain local paths, query text or connection details.
            logging.getLogger(__name__).warning("Knowledge search unavailable (%s)", type(exc).__name__)
            return {"status": "unavailable", "matches": [], "error_code": "knowledge_index_unavailable"}

        return {"status": "ok" if matches else "not_found", "backend": backend, "matches": matches}

    return knowledge_search


knowledge_search = build_knowledge_search()
