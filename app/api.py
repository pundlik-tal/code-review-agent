"""FastAPI backend: submit a PR URL, poll for the review, optionally publish it to GitHub.

Run:  uvicorn app.api:create_app --factory --host 127.0.0.1 --port 8000
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.config import Settings, configure_tracing, load_settings
from app.github.client import GitHubClient, GitHubError, HttpGitHubClient
from app.github.url import InvalidPRUrl, parse_pr_url
from app.graph.pr_workflow import run_pr_review
from app.llm import LangChainStructuredLLM, StructuredLLM
from app.publisher import PublishError, publish_review
from app.store import ReviewStore

logger = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"


class ReviewRequest(BaseModel):
    pr_url: str


def create_app(settings: Optional[Settings] = None, *, store: Optional[ReviewStore] = None,
               llm_factory: Optional[Callable[[Settings], StructuredLLM]] = None,
               github_factory: Optional[Callable[[Settings], GitHubClient]] = None) -> FastAPI:
    if settings is None:
        settings = load_settings()
        configure_tracing(settings)
    store = store or ReviewStore(settings.review_db_path)
    store.mark_interrupted()
    make_llm = llm_factory or (lambda s: LangChainStructuredLLM(s))
    make_github = github_factory or (lambda s: HttpGitHubClient(
        s.github_token, base_url=s.github_api_url, timeout_s=s.github_timeout_s))

    app = FastAPI(title="PR Review Agent")

    def _run(review_id: str, pr_url: str) -> None:
        try:
            state = run_pr_review(pr_url, settings, make_llm(settings), make_github(settings))
            store.complete(review_id, state["final_response"])
        except Exception as exc:  # noqa: BLE001 - a job must always end in a terminal state
            logger.exception("review %s failed", review_id)
            store.fail(review_id, f"{type(exc).__name__}: {exc}")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.post("/api/reviews", status_code=202)
    def submit(req: ReviewRequest, background: BackgroundTasks) -> dict[str, Any]:
        try:
            parse_pr_url(req.pr_url)
        except InvalidPRUrl as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        review_id = store.create(req.pr_url.strip())
        background.add_task(_run, review_id, req.pr_url.strip())
        return {"id": review_id, "status": "running"}

    @app.get("/api/reviews/{review_id}")
    def get_review(review_id: str) -> dict[str, Any]:
        row = store.get(review_id)
        if row is None:
            raise HTTPException(status_code=404, detail="review not found")
        return row

    @app.post("/api/reviews/{review_id}/publish")
    def publish(review_id: str) -> dict[str, Any]:
        row = store.get(review_id)
        if row is None:
            raise HTTPException(status_code=404, detail="review not found")
        if row["published_url"]:
            raise HTTPException(status_code=409, detail="this review was already published")
        if not settings.github_token:
            raise HTTPException(status_code=400, detail="GITHUB_TOKEN with write access is required to publish")
        try:
            result = publish_review(make_github(settings), row["report"] or {})
        except PublishError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except GitHubError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        store.set_published(review_id, result["html_url"])
        return result

    return app
