import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.api import create_app
from app.config import load_settings
from app.main import main as cli_main
from app.publisher import PublishError, build_review, publish_review
from app.store import ReviewStore
from tests.helpers import (
    PR_URL, FakeGitHub, FakeLLM, evaluation, make_settings, pr_finding, review_pass, verification,
)
from app.graph.pr_workflow import run_pr_review


def completed_report(*findings):
    llm = FakeLLM(review=[review_pass(*findings)],
                  verify=[verification(*[(i, "confirmed") for i in range(len(findings))])], evaluate=[evaluation()])
    return run_pr_review(PR_URL, make_settings(), llm, FakeGitHub())["final_response"]


# ------------------------------------------------------------------ publisher
def test_review_payload_splits_inline_and_file_level():
    report = completed_report(pr_finding(12, title="inline one"), pr_finding(1, category="security", title="file level"))
    body, comments = build_review(report)
    assert [(c["path"], c["line"], c["side"]) for c in comments] == [("app/pay.py", 12, "RIGHT")]
    assert "inline one" in comments[0]["body"] and "file level" in body and "Automated" in body


def test_publish_posts_one_comment_review_pinned_to_head_sha():
    gh = FakeGitHub()
    result = publish_review(gh, completed_report(pr_finding()))
    assert len(gh.reviews) == 1 and gh.reviews[0]["head_sha"] == "abc123"
    assert result["inline_comments"] == 1


def test_publish_refuses_empty_or_failed_reviews():
    with pytest.raises(PublishError, match="no findings"):
        build_review(completed_report())
    with pytest.raises(PublishError, match="completed"):
        build_review({"completion_status": "error"})


# ------------------------------------------------------------------ store
def test_store_roundtrip_and_restart_marks_running_as_interrupted(tmp_path):
    db = str(tmp_path / "r.db")
    store = ReviewStore(db)
    a, b = store.create(PR_URL), store.create(PR_URL)
    store.complete(a, {"completion_status": "completed", "error": None, "findings": []})
    assert store.get(a)["report"]["findings"] == [] and store.get(b)["status"] == "running"
    assert ReviewStore(db).mark_interrupted() == 1          # simulated restart
    assert store.get(b)["status"] == "error" and "interrupted" in store.get(b)["error"]
    assert store.get(a)["status"] == "completed" and store.get("nope") is None


def test_store_uses_parameterised_queries(tmp_path):
    store = ReviewStore(str(tmp_path / "r.db"))
    nasty = "x'); DROP TABLE reviews;--"
    review_id = store.create(nasty)
    assert store.get(review_id)["pr_url"] == nasty
    with sqlite3.connect(str(tmp_path / "r.db")) as conn:
        assert conn.execute("SELECT count(*) FROM reviews").fetchone()[0] == 1


# ------------------------------------------------------------------ API
@pytest.fixture
def api(tmp_path):
    gh = FakeGitHub()
    llm = FakeLLM(review=[review_pass(pr_finding())], verify=[verification((0, "confirmed"))], evaluate=[evaluation()])
    app = create_app(make_settings(), store=ReviewStore(str(tmp_path / "r.db")),
                     llm_factory=lambda s: llm, github_factory=lambda s: gh)
    return TestClient(app), gh


def test_submit_poll_and_render(api):
    client, gh = api
    r = client.post("/api/reviews", json={"pr_url": PR_URL})
    assert r.status_code == 202
    row = client.get(f"/api/reviews/{r.json()['id']}").json()
    assert row["status"] == "completed" and row["report"]["summary"]["changes_requested"] == 1
    assert "create_review" not in gh.calls                     # nothing is posted without the explicit action
    assert "Review pull request" in client.get("/").text


def test_invalid_url_and_unknown_id(api):
    client, _ = api
    assert client.post("/api/reviews", json={"pr_url": "https://evil.com/x"}).status_code == 400
    assert client.get("/api/reviews/doesnotexist").status_code == 404


def test_publish_is_explicit_and_only_once(api):
    client, gh = api
    review_id = client.post("/api/reviews", json={"pr_url": PR_URL}).json()["id"]
    first = client.post(f"/api/reviews/{review_id}/publish")
    assert first.status_code == 200 and len(gh.reviews) == 1
    assert client.post(f"/api/reviews/{review_id}/publish").status_code == 409
    assert len(gh.reviews) == 1


def test_publish_requires_token_and_completed_review(tmp_path):
    app = create_app(make_settings(github_token=""), store=ReviewStore(str(tmp_path / "r.db")),
                     llm_factory=lambda s: FakeLLM(review=[review_pass()], evaluate=[evaluation()]),
                     github_factory=lambda s: FakeGitHub())
    client = TestClient(app)
    review_id = client.post("/api/reviews", json={"pr_url": PR_URL}).json()["id"]
    assert client.post(f"/api/reviews/{review_id}/publish").status_code == 400


def test_job_always_reaches_a_terminal_state_on_unexpected_crash(tmp_path):
    def boom(settings):
        raise RuntimeError("factory exploded")

    app = create_app(make_settings(), store=ReviewStore(str(tmp_path / "r.db")),
                     llm_factory=boom, github_factory=lambda s: FakeGitHub())
    client = TestClient(app)
    review_id = client.post("/api/reviews", json={"pr_url": PR_URL}).json()["id"]
    row = client.get(f"/api/reviews/{review_id}").json()
    assert row["status"] == "error" and "factory exploded" in row["error"]


# ------------------------------------------------------------------ CLI
def test_cli_prints_report_and_publishes_only_with_flag(monkeypatch, capsys):
    gh = FakeGitHub()
    llm = FakeLLM(review=[review_pass(pr_finding())], verify=[verification((0, "confirmed"))], evaluate=[evaluation()])
    monkeypatch.setattr("app.main.load_settings", lambda: make_settings())
    monkeypatch.setattr("app.main.HttpGitHubClient", lambda *a, **k: gh)
    monkeypatch.setattr("app.main.LangChainStructuredLLM", lambda s: llm)
    assert cli_main(["--pr-url", PR_URL]) == 0
    assert "Changes requested: 1" in capsys.readouterr().out and gh.reviews == []
    llm.script = {"review": [review_pass(pr_finding())], "verify": [verification((0, "confirmed"))],
                  "evaluate": [evaluation()]}
    assert cli_main(["--pr-url", PR_URL, "--publish"]) == 0 and len(gh.reviews) == 1


def test_cli_publish_needs_token_and_bad_url_exit_code(monkeypatch, capsys):
    monkeypatch.setattr("app.main.load_settings", lambda: make_settings(github_token=""))
    assert cli_main(["--pr-url", PR_URL, "--publish"]) == 2
    monkeypatch.setattr("app.main.load_settings", lambda: make_settings())
    monkeypatch.setattr("app.main.LangChainStructuredLLM", lambda s: FakeLLM())
    assert cli_main(["--pr-url", "nope"]) == 1
    assert "could not be completed" in capsys.readouterr().out


def test_settings_read_github_token_and_db_path():
    s = load_settings({"OPENAI_API_KEY": "k", "GITHUB_TOKEN": " tok ", "REVIEW_DB_PATH": "x.db"})
    assert (s.github_token, s.review_db_path) == ("tok", "x.db")
