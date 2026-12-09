import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.api import create_app
from app.config import load_settings
from app.github.client import GitHubError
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


# ------------------------------------------------------------------ stored reviews
def reviewing_llm():
    return FakeLLM(review=[review_pass(pr_finding())], verify=[verification((0, "confirmed"))], evaluate=[evaluation()])


class Server:
    """An app over a shared database, so a test can "restart" it with other settings."""

    def __init__(self, db, gh=None, llm=None, **settings):
        self.gh, self.llm = gh or FakeGitHub(), llm or reviewing_llm()
        self.client = TestClient(create_app(make_settings(**settings), store=ReviewStore(db),
                                            llm_factory=lambda s: self.llm, github_factory=lambda s: self.gh))

    def submit(self, url=PR_URL, **body):
        return self.client.post("/api/reviews", json={"pr_url": url, **body}).json()


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "r.db")


@pytest.mark.parametrize("url", [PR_URL, PR_URL + "/files", "https://www.github.com/ACME/Shop/pull/7?tab=1"])
def test_unchanged_pr_returns_stored_review_without_llm_calls(db, url):
    server = Server(db)
    first = server.submit()
    calls = list(server.llm.calls)
    again = server.submit(url)
    assert first["cached"] is False
    assert again == {"id": first["id"], "status": "completed", "cached": True}
    assert server.llm.calls == calls


def test_title_and_description_edits_reuse_the_stored_review(db):
    server = Server(db)
    first = server.submit()
    server.gh.pr.update(title="Fix pricing (typo)", body="new text")
    assert server.submit()["id"] == first["id"]


@pytest.mark.parametrize("change", [{"head": {"sha": "def456"}}, {"base": {"sha": "base1", "ref": "release"}}])
def test_changed_code_is_reviewed_again(db, change):
    server = Server(db)
    first = server.submit()
    server.gh.pr.update(change)
    second = server.submit()
    assert second["cached"] is False and second["id"] != first["id"]


@pytest.mark.parametrize("settings", [{"llm_model": "other-model"}, {"llm_provider": "anthropic"},
                                      {"confidence_threshold": 0.8}, {"max_review_passes": 3}])
def test_changed_backend_settings_are_reviewed_again(db, settings):
    first = Server(db).submit()
    second = Server(db, **settings).submit()
    assert second["cached"] is False and second["id"] != first["id"]


def test_secrets_and_timeouts_do_not_invalidate_stored_reviews(db):
    first = Server(db).submit()
    assert Server(db, llm_api_key="rotated", github_token="new", llm_timeout_s=5).submit()["id"] == first["id"]


def test_force_runs_a_fresh_review(db):
    server = Server(db)
    first = server.submit()
    forced = server.submit(force=True)
    assert forced["cached"] is False and forced["id"] != first["id"]
    assert server.submit()["id"] == forced["id"]               # the newest result is the one reused
    assert server.client.get("/api/pulls").json()[0]["review_count"] == 2


def test_failed_review_is_not_reused(db):
    failed = Server(db, llm=FakeLLM(review=[RuntimeError("llm down")])).submit()
    server = Server(db)
    second = server.submit()
    assert second["cached"] is False and second["id"] != failed["id"]
    assert server.client.get("/api/pulls").json()[0]["review_count"] == 1


@pytest.mark.parametrize("force", [False, True])
def test_submit_joins_a_review_that_is_still_running(db, force):
    server = Server(db)
    done = server.submit()
    with sqlite3.connect(db) as conn:  # put the job back in flight
        conn.execute("UPDATE reviews SET status='running' WHERE id=?", (done["id"],))
    assert server.submit(force=force) == {"id": done["id"], "status": "running", "cached": False}


def test_github_failure_during_lookup_never_serves_a_stored_review(db):
    first = Server(db).submit()
    server = Server(db, gh=FakeGitHub(error=GitHubError("rate limited")))
    second = server.submit()
    assert second["cached"] is False and second["id"] != first["id"]
    assert "rate limited" in server.client.get(f"/api/reviews/{second['id']}").json()["error"]


def test_reviewed_prs_and_run_history(db):
    server = Server(db)
    assert server.client.get("/api/pulls").json() == []
    first = server.submit()
    server.submit()                                            # stored hit: not counted
    server.gh.pr["head"] = {"sha": "def4567890"}
    second = server.submit()
    other = server.submit("https://github.com/acme/shop/pull/8")

    prs = server.client.get("/api/pulls").json()
    assert [(p["number"], p["review_count"], p["latest_review_id"]) for p in prs] == [
        (8, 1, other["id"]), (7, 2, second["id"])]
    assert (prs[1]["title"], prs[1]["verdict"], prs[1]["finding_count"], prs[1]["llm_model"]) == (
        "Fix pricing", "changes_requested", 1, "test-model")

    runs = server.client.get("/api/pulls/ACME/shop/7/reviews").json()
    assert [(r["run"], r["id"], r["head_sha"]) for r in runs] == [
        (2, second["id"], "def4567"), (1, first["id"], "abc123")]


def test_old_database_is_migrated_listed_and_not_reused(db):
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE reviews (id TEXT PRIMARY KEY, pr_url TEXT NOT NULL, status TEXT NOT NULL, "
                     "report_json TEXT, error TEXT, published_url TEXT, "
                     "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
        conn.execute("INSERT INTO reviews VALUES ('old', ?, 'completed', ?, NULL, NULL, ?, ?)",
                     (PR_URL, json.dumps(completed_report(pr_finding())),
                      "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"))
    server = Server(db)
    [pr] = server.client.get("/api/pulls").json()
    assert (pr["latest_review_id"], pr["review_count"], pr["llm_model"]) == ("old", 1, None)
    assert server.client.get("/api/pulls/acme/shop/7/reviews").json()[0]["head_sha"] == "abc123"
    assert server.submit()["cached"] is False
    ReviewStore(db)                                            # migrating twice is harmless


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


def run_ci(monkeypatch, db, gh, llm):
    monkeypatch.setattr("app.main.load_settings", lambda: make_settings(review_db_path=db))
    monkeypatch.setattr("app.main.HttpGitHubClient", lambda *a, **k: gh)
    monkeypatch.setattr("app.main.LangChainStructuredLLM", lambda s: llm)
    return cli_main(["--pr-url", PR_URL, "--ci", "--publish"])


def test_ci_does_not_repost_findings_on_the_next_run(monkeypatch, capsys, db):
    gh = FakeGitHub()
    assert run_ci(monkeypatch, db, gh, reviewing_llm()) == 0 and len(gh.reviews) == 1
    assert run_ci(monkeypatch, db, gh, reviewing_llm()) == 0 and len(gh.reviews) == 1
    assert "Nothing new to post" in capsys.readouterr().err


def test_ci_succeeds_without_posting_when_there_are_no_findings(monkeypatch, db):
    gh = FakeGitHub()
    llm = FakeLLM(review=[review_pass()], evaluate=[evaluation()])
    assert run_ci(monkeypatch, db, gh, llm) == 0 and gh.reviews == []


def test_ci_does_not_fail_on_an_unsupported_pr(monkeypatch, capsys, db):
    gh = FakeGitHub(files=[])
    assert run_ci(monkeypatch, db, gh, FakeLLM()) == 0 and gh.reviews == []
    assert "invalid_input" in capsys.readouterr().out


def test_settings_read_github_token_and_db_path():
    s = load_settings({"OPENAI_API_KEY": "k", "GITHUB_TOKEN": " tok ", "REVIEW_DB_PATH": "x.db"})
    assert (s.github_token, s.review_db_path) == ("tok", "x.db")
