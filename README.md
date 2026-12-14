# PR Review Agent (LangGraph + LangSmith)

Paste a GitHub pull request URL, get an AI-generated review: bugs and regressions, security issues,
performance problems, error handling, edge cases, maintainability and missing tests, each with a
file/line reference, severity, confidence and a suggested fix. The review is shown in a small web UI
(or the CLI); publishing it to the PR as GitHub comments is a separate, explicit step.

**MVP scope:** Python only, **exactly one changed `.py` file per PR** (other files are ignored; zero or
several `.py` files are rejected with a clear message), local use without UI authentication.

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows   (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
copy .env.example .env            # LLM provider key, GITHUB_TOKEN, optional LangSmith key
pip install langchain-anthropic   # only if you use a provider other than OpenAI, see below
```

Python 3.11+.

## LLM providers

Provider-agnostic: only LangChain's `with_structured_output` is used. Pick one in `.env`:

| `LLM_PROVIDER` (aliases) | Package to install | Key variable | Default model |
|---|---|---|---|
| `openai` (`chatgpt`) | `langchain-openai` | `OPENAI_API_KEY` | `gpt-4o-mini` |
| `anthropic` (`claude`) | `langchain-anthropic` | `ANTHROPIC_API_KEY` | `claude-sonnet-5-5` |
| `google` (`gemini`) | `langchain-google-genai` | `GOOGLE_API_KEY` | `gemini-3.5-flash-lite` |
| `mistral` | `langchain-mistralai` | `MISTRAL_API_KEY` | `mistral-small-latest` |
| `openrouter` | `langchain-openai` | `OPENROUTER_API_KEY` | `meta-llama/llama-3.3-70b-instruct:free` |
| `ollama` (local) | `langchain-ollama` | none | `llama3.1` |

Set `LLM_MODEL` explicitly (defaults can go stale). Use a model with structured-output/tool-calling support.
Adding a provider = one entry in `app/providers.py`.

**Privacy:** the PR title/description, the diff and the full text of the reviewed file are sent to the
configured LLM provider. With [context gathering](#context-gathering-react-step) on, other Python files from the
repository can be sent too. Do not point this at code you may not share with that provider.

## GitHub access

`GITHUB_TOKEN` (personal access token). Public repos work without one but hit a low rate limit.

- Read a private repo: fine-grained token with *Pull requests: read* and *Contents: read*.
- Publish comments: also *Pull requests: write*.

The token stays server-side and is never logged or sent to the LLM.

## Run

Web UI:

```bash
uvicorn app.api:create_app --factory --host 127.0.0.1 --port 8000
# open http://127.0.0.1:8000, paste a PR URL, click "Review pull request"
```

CLI:

```bash
python -m app.main --pr-url https://github.com/<owner>/<repo>/pull/<n>
python -m app.main --pr-url ... --json        # machine-readable
python -m app.main --pr-url ... --publish     # also post the review to the PR (needs write token)
pytest                                        # unit tests: no network, no API keys needed
```

API: `POST /api/reviews {"pr_url": ..., "force": false}` → `202 {id, status, cached}`;
`GET /api/reviews/{id}` → status + report; `POST /api/reviews/{id}/publish` → posts the review (once);
`GET /api/pulls` → reviewed PRs with their review counts;
`GET /api/pulls/{owner}/{repo}/{number}/reviews` → every completed review of one PR. Jobs are stored in SQLite
(`REVIEW_DB_PATH`, default `reviews.db`); jobs still running at restart are marked `error: interrupted`.
The server has no user authentication: bind it to localhost only.

## Stored reviews

The web UI and API don't review the same thing twice. A submit returns the stored result
(`cached: true`, no LLM call) when a completed review matches all of:

- the PR (owner/repo/number, however the URL is written);
- its code: head commit SHA and base branch;
- the backend settings: LLM provider and model, max passes, confidence threshold, file size limit,
  context gathering on or off, agent and prompt versions, and the prompt files' contents.

Editing only the PR title or description does not trigger a new review. Failed reviews are never reused.
"Re-review anyway" (`force: true`) runs a fresh one. If you change review logic in code, bump `AGENT_VERSION`
in `app/config.py` so older results stop matching. Settings are read at startup, so restart the server after
editing `.env`.

The **Reviewed PRs** list shows how many times each PR was actually reviewed and opens any past run.
Reviews saved before this feature are listed but never reused. The CLI always runs a fresh review.

## Follow-up reviews

In the web UI and API, a review of a PR that already has a completed review builds on it:

- Only the changes since the last reviewed commit are reviewed.
- The report lists **new** findings, earlier ones **still open**, and ones now **resolved**. The verdict counts
  new and still-open findings.
- Earlier open findings are never reported again as new.
- Publishing posts only findings that no earlier publish already posted, including open ones never posted.

If the new commits don't touch the reviewed file, open findings are carried forward without any LLM call.
The full diff is reviewed instead (still without repeats) when there are no new commits (`force`, or changed
settings), the branch was rebased or force-pushed, the base branch or reviewed file changed, or GitHub can't
provide the comparison.

## Configuration (`.env`)

| Variable | Meaning |
|---|---|
| `LLM_PROVIDER`, `LLM_MODEL`, `<PROVIDER>_API_KEY` | See above. Startup fails naming the missing variable. |
| `GITHUB_TOKEN` | GitHub access token (optional for public repos; required to publish). |
| `REVIEW_DB_PATH` | SQLite file for review jobs (default `reviews.db`). |
| `LLM_THINKING`, `LLM_EFFORT` | Anthropic only, optional. `LLM_THINKING=summarized` returns readable summaries of the model's adaptive thinking (logged per call, and visible in LangSmith); `LLM_EFFORT` is `low`, `medium`, `high`, `xhigh` or `max`. Empty = model defaults. Thinking tokens are billed whether or not you display them; the summary is not the raw chain of thought. |
| `GATHER_CONTEXT` | `true` turns on [context gathering](#context-gathering-react-step) (default off). |
| `LANGSMITH_TRACING`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT` | Optional tracing (default project `pr-review-agent`). Run metadata has no code or PR content, but LangSmith also records LLM call inputs/outputs, which **include the diff and file source**: leave tracing off for code you can't share with LangSmith. |
| `APP_ENV` | Label sent as trace metadata. |

Fixed in `app/config.py`: max 2 review passes, confidence threshold 0.6, reviewed file ≤ 60,000 characters,
LLM timeout 60 s, 1 LLM retry, GitHub timeout 20 s.

## Context gathering (ReAct step)

By default the agent sees only the reviewed file, so it can't tell that a change breaks a caller elsewhere.
With `GATHER_CONTEXT=true`, a `gather_context` step runs once before the first review pass. The LLM works in a
Reason + Act loop: it picks a tool, reads the result, and picks again until it chooses to finish.

| Tool | What it does |
|---|---|
| `search_callers(function_name)` | Finds calls to that name in the repository's Python files, nearest folders first. |
| `read_file(path)` | Returns one other Python file from the repository. |
| `finish` | Ends the loop. |

The results are given to the reviewer, verifier and evaluator. Findings are still reported only on the reviewed
file. If gathering fails (LLM error, rate limit), the review continues with whatever was collected.

Limits: 5 tool calls, 20 files fetched, 20 caller matches per search, 4,000 characters per result. Calls are
matched by name only, so same-named methods also show up, and large repositories are only partly searched.

Cost: up to 5 extra LLM calls and about 21 extra GitHub requests per review. Set `GITHUB_TOKEN`; without it the
limit is 60 requests an hour.

## Architecture

```mermaid
flowchart LR
    user([User]) --> app["Web UI / CLI"]
    app --> agent["Review agent<br/>(LangGraph)"]
    app <--> db[("SQLite<br/>saved reviews")]
    agent <--> github[["GitHub"]]
    agent <--> llm[["LLM provider"]]
```

## Request sequence (web UI)

```mermaid
sequenceDiagram
    actor U as User
    participant A as App
    participant GH as GitHub
    participant L as LLM

    U->>A: Submit PR URL
    A->>GH: Fetch PR and diff
    A->>L: Review and verify
    L-->>A: Findings
    A-->>U: Show report
    opt User clicks Publish
        A->>GH: Post review comments
    end
```

## How it works

One LangGraph workflow with specialised LLM agents and two loops. Blue boxes are LLM agents, grey boxes are
plain code and tools.

```mermaid
flowchart TD
    url([PR URL]) --> prep["Prepare<br/>tools: GitHub API, diff parser,<br/>AST analyzer, secret scan"]
    prep --> context

    subgraph react["ReAct loop: optional, max 5 tool calls"]
        context["Context agent"]
        tools["Tools<br/>search_callers, read_file"]
        context -->|act| tools
        tools -->|observe| context
    end

    context --> reviewer

    subgraph reflect["Reflection loop: max 2 passes"]
        reviewer["Reviewer agent"] --> verifier["Verifier agent"]
        verifier --> evaluator["Evaluator agent"]
        evaluator -->|gaps found| reviewer
    end

    evaluator -->|done| report["Report<br/>de-duplicate and sort"]
    report -->|human approves| publish["Publish to GitHub"]

    classDef agent fill:#dbeafe,stroke:#2563eb,color:#111
    classDef code fill:#f3f4f6,stroke:#6b7280,color:#111
    class context,reviewer,verifier,evaluator agent
    class prep,tools,report,publish code
```

| Pattern | Where | Purpose |
|---|---|---|
| ReAct (reason, act, observe) | Context agent | The LLM chooses which tool to call to look up related code. |
| Generator and critic | Reviewer, then Verifier | A second, skeptical agent rejects wrong findings. |
| Reflection (evaluator loop) | Evaluator | Sends the Reviewer back to cover gaps. Code decides when to stop. |
| Human in the loop | Publish | Nothing is posted to GitHub unless you ask. |

The agents are separate LLM roles, each with its own prompt, run by the same graph. Follow-up reviews add one
more agent first, which checks whether earlier findings are resolved.

| Node | What it does | LLM? |
|---|---|---|
| `validate_pr_url` | Strict parse of `https://github.com/<owner>/<repo>/pull/<n>`. The URL is only parsed, never fetched. | no |
| `fetch_pr_details` | PR title, body, author, base/head SHA. | no |
| `fetch_pr_diff` | Changed files; applies the one-`.py`-file rule; fetches the file at the head SHA. | no |
| `analyze_changes` | Parses hunks (exact new-file line numbers), AST analysis, secret scan on added lines. | no |
| `check_previous` | Follow-ups only: moves earlier findings to their new lines and decides which are still open or resolved. Skips straight to `aggregate_findings` if nothing new needs review. | yes |
| `gather_context` | Only with `GATHER_CONTEXT=true`: the LLM looks up callers and related files. Skipped otherwise. | yes |
| `review_changes` | Reviews the diff in the context of the full file across the 7 categories. | yes |
| `verify_findings` | Drops findings on lines that don't exist, demotes findings on untouched lines to file-level, then a skeptical LLM pass confirms/adjusts/rejects each; low-confidence findings are removed. | yes |
| `evaluate_review` | Scores completeness, accuracy, false-positive risk; lists gaps. | yes |
| `route_decision` | Another pass only if the evaluator wants one **and** budget remains **and** the last pass added new verified findings. | no |
| `aggregate_findings` | De-duplicates (same category, nearby line or similar title), keeps highest severity, sorts. | no |
| `finalize_review` | Builds the report. Verdict: `changes_requested` if any critical/high finding, else `comment`, or `no_issues`. | no |

Finding format: `file`, `line` (new-file line, or `null` for file-level), `severity` (critical/high/medium/low),
`category` (`functional_bug`, `security`, `performance`, `error_handling`, `edge_case`, `maintainability`,
`testing`), `title`, `description`, `suggested_fix`, `confidence` (0–1).

**Publishing** (`--publish` / "Publish to GitHub" button) posts one GitHub review with `event=COMMENT`
pinned to the reviewed commit: inline comments for findings on diff lines, file-level findings in the review
body. It never approves or requests changes, and nothing is posted unless you ask.

**Prompt-injection posture:** PR title, description, diff, source and related files are untrusted; they are
wrapped in tags and the prompts instruct the model to treat them as data. Nothing from the PR is executed, and
the LLM cannot redirect findings to other files (the file is pinned). With context gathering on, the LLM does
choose tool calls, so injected text could influence which files it reads and what the review says. The tools
are read-only, limited to Python files listed in the same repository at the head commit, and capped at 5 calls.
Known secret patterns are redacted from those files, on a best-effort basis.

## Tests and evals

`pytest` uses fakes for GitHub and the LLM and a guard that fails any test that opens a network connection.
Opt-in live eval (real LLM, in-memory GitHub, never publishes):

```bash
RUN_LIVE_EVALS=1 python -m evals.run_evals     # recall on known issues, false-positive rate
```

Dataset in `evals/cases.py`: 4 PRs with a known issue (empty-list division, SQL injection, mutable default,
swallowed exception) and 1 clean refactor to measure false positives.

## Known limitations

- Python only; one changed `.py` file per PR; files over 60,000 characters are rejected (not truncated).
- No UI authentication, single GitHub token for all users (GitHub App/OAuth is a later phase).
- Follow-ups treat a new issue of the same category within 3 lines of a still-open one as a repeat, and can
  miss a bug that new code causes on a distant, unchanged line. Comments written by people or other tools
  on GitHub are not considered.
- LLM findings can be wrong even after verification; the line anchoring and verification reduce, not remove, this.
- Live LLM and live GitHub calls were not exercised during development (no credentials in the dev
  environment); GitHub behaviour is covered with `httpx.MockTransport` using documented API shapes.
  Check one real PR end-to-end before relying on it, including `--publish` against a throwaway PR.

## Layout

`app/graph` (state, workflow, routing) · `app/github` (url parsing, REST client) · `app/tools`
(diff_parser, context, context_gatherer, secret_scan, findings, history, code_analyzer) · `app/schemas/pr_review.py` ·
`app/prompts` (versioned `.txt`) · `app/llm.py`, `app/providers.py` · `app/report.py` · `app/publisher.py` ·
`app/store.py` (SQLite) · `app/fingerprint.py` · `samples/` (demo PRs, see samples/README.md) · `app/api.py` + `app/static/index.html` · `app/main.py` (CLI) · `evals/`.
