"""FastAPI backend: submit a PR URL, poll for the review, optionally publish it to GitHub.

Run:  uvicorn app.api:create_app --factory --host 127.0.0.1 --port 8000
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.config import Settings, configure_tracing, load_settings
from app.fingerprint import review_fingerprint
from app.github.client import GitHubClient, GitHubError, HttpGitHubClient
from app.github.url import InvalidPRUrl, PRRef, parse_pr_url
from app.graph.pr_workflow import run_pr_review
from app.llm import LangChainStructuredLLM, StructuredLLM
from app.publisher import PublishError, publish_review
from app.store import ReviewStore
from app.tools.history import with_ids

logger = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"


class ReviewRequest(BaseModel):
    pr_url: str
    force: bool = False  # review again even if a stored result matches


def _show_agent_logs() -> None:
    """Print the agent's step-by-step log (node steps, ReAct thoughts and tool calls) to the server console."""
    log = logging.getLogger("app")
    if not log.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%H:%M:%S"))
        log.addHandler(handler)
        log.propagate = False
    log.setLevel(logging.INFO)


def create_app(settings: Optional[Settings] = None, *, store: Optional[ReviewStore] = None,
               llm_factory: Optional[Callable[[Settings], StructuredLLM]] = None,
               github_factory: Optional[Callable[[Settings], GitHubClient]] = None) -> FastAPI:
    if settings is None:
        settings = load_settings()
        configure_tracing(settings)
        _show_agent_logs()
    store = store or ReviewStore(settings.review_db_path)
    store.mark_interrupted()
    make_llm = llm_factory or (lambda s: LangChainStructuredLLM(s))
    make_github = github_factory or (lambda s: HttpGitHubClient(
        s.github_token, base_url=s.github_api_url, timeout_s=s.github_timeout_s))

    app = FastAPI(title="PR Review Agent")
    submit_lock = threading.Lock()  # so two simultaneous submits can't both start a review

    def _current_code(ref: PRRef) -> tuple[Optional[str], Optional[str]]:
        """(head SHA, base branch) of the PR now, or (None, None) if GitHub can't tell us."""
        try:
            pr = make_github(settings).get_pr(ref)
        except GitHubError as exc:
            logger.warning("could not check %s for a stored review: %s", ref.slug, exc)
            return None, None
        return (pr.get("head") or {}).get("sha"), (pr.get("base") or {}).get("ref")

    def _run(review_id: str, pr_url: str) -> None:
        try:
            previous = store.baseline(parse_pr_url(pr_url).key)
            state = run_pr_review(pr_url, settings, make_llm(settings), make_github(settings), previous=previous)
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
            ref = parse_pr_url(req.pr_url)
        except InvalidPRUrl as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        pr_url = req.pr_url.strip()
        head_sha, base_ref = _current_code(ref)
        fingerprint = review_fingerprint(settings)
        with submit_lock:
            if head_sha:  # never serve a stored result when the current code is unknown
                match = store.find_reusable(ref.key, head_sha, base_ref, fingerprint,
                                            include_completed=not req.force)
                if match:
                    return {**match, "cached": match["status"] == "completed"}
            review_id = store.create(pr_url, head_sha=head_sha, base_ref=base_ref, fingerprint=fingerprint,
                                     llm_provider=settings.llm_provider, llm_model=settings.llm_model)
        background.add_task(_run, review_id, pr_url)
        return {"id": review_id, "status": "running", "cached": False}

    @app.get("/api/pulls")
    def reviewed_prs() -> list[dict[str, Any]]:
        return store.list_reviewed_prs()

    @app.get("/api/pulls/{owner}/{repo}/{number}/reviews")
    def pr_reviews(owner: str, repo: str, number: int) -> list[dict[str, Any]]:
        return store.list_reviews(PRRef(owner, repo, number).key)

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
        posted = store.published_finding_ids(row["pr_key"])
        try:
            result = publish_review(make_github(settings), with_ids(review_id, row["report"] or {}), posted)
        except PublishError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except GitHubError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        store.set_published(review_id, result["html_url"])
        return result

    return app
