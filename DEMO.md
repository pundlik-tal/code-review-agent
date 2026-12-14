# Demo guide: agentic patterns in the PR review agent

About 20 minutes. You show three things side by side: the **web UI** (findings and the Agent trace panel), the
**server console** (step-by-step logs) and **LangSmith** (the run as a tree, with each tool call as its own span).

Demo PRs, all against the throwaway base branch `demo/showcase-base` (do not merge them):

| PR | Branch | Purpose |
|---|---|---|
| #16 | `demo/pr-discounts` | Main demo: every pattern in one run |
| #17 | `demo/pr-clean-refactor` | Clean refactor: false-positive guard |

## 0. Prep (once)

1. Check out a branch that has the trace panel and logging (this branch, or `main` once it is merged).
2. In `.env` set:
   - `LLM_PROVIDER`, `LLM_MODEL` and the matching `<PROVIDER>_API_KEY`
   - `GITHUB_TOKEN` (read is enough; step 5 needs write access)
   - `GATHER_CONTEXT=true`
   - `LANGSMITH_TRACING=true`, `LANGSMITH_API_KEY`, optionally `LANGSMITH_PROJECT`
3. Activate the environment: `.venv\Scripts\activate`.
4. Start the server and leave the console visible:
   ```bash
   uvicorn app.api:create_app --factory --host 127.0.0.1 --port 8000
   ```
   Restart it after any `.env` change; settings are read at startup.
5. Open http://127.0.0.1:8000, the LangSmith project, and the README diagram ("How it works") as your map.

Tracing sends the diff and file source to LangSmith. Only do this with code you can share.

## 1. Warm-up: the graph, offline and deterministic (3 min)

```bash
python -m samples.run_demo
```

Four scripted PRs run through the real graph with no network and no keys.

| Sample | Pattern shown |
|---|---|
| `security` | Tools before the LLM: the secret scan finds the key first. Code drops impossible lines. The Verifier rejects a style nit. |
| `two_pass` | Reflection loop: the Evaluator lists a gap and code decides to loop. |
| `clean` | False-positive guard. |
| `rejected` | Input gate: rejected with 0 LLM calls. |

Point at the `how` column of the trace: it shows which steps are code and which are the LLM.

## 2. Clean PR: critic and false-positive guard (2 min)

In the UI, submit `https://github.com/pundlik-tal/code-review-agent/pull/17`.

Expected: no issues. The Reviewer may propose candidates, but the Verifier and the 0.6 confidence threshold remove them.

## 3. Main demo: PR #16, all patterns in one run (8 min)

In the UI, submit `https://github.com/pundlik-tal/code-review-agent/pull/16`. Watch the server console while it runs,
then open the **Agent trace** panel under the findings.

| Trace step | What to say | Pattern |
|---|---|---|
| `validate_pr_url`, `fetch_*` | The gate allows exactly one `.py` file. | Fail-fast gate |
| `analyze_changes` | The hard-coded `PROMO_API_KEY` is reported as critical. No LLM was called. | Tools before the LLM |
| `gather_context` | The model calls `search_callers(apply_discount)`, then `read_file(sample_app/showcase/report.py)`, then finishes. Each call shows the model's reason. Cap: 5 calls. | ReAct (reason, act, observe) |
| `review_changes` | The finding that `report.py` breaks (a dict used in arithmetic) exists only because of the context step. | Context-aware review |
| `verify_findings` | Code drops bad lines first. Then a skeptical LLM confirms or rejects each finding. | Generator and critic |
| `evaluate_review`, `route_decision` | The evaluator reports gaps (empty-list division, swallowed exception). Code, not the LLM, decides on a second pass. | Reflection loop, code-owned budget (max 2) |
| `aggregate_findings`, `finalize_review` | De-duplicate, sort, verdict `changes_requested`. | Deterministic routing |

**Server console.** Each graph step logs `step N <node> (<kind>, pass P, T ms): <detail>`. Each ReAct round logs
`ReAct n/5 thought: ...` and then `ReAct n/5 action: search_callers(x) -> ok | <first line of the result>`.

**LangSmith.** Open the run: LLM calls appear per agent, and each context tool call is its own tool span under
`gather_context`, with the argument as input, the result as output, and the model's `thought` in its metadata.

The thought is a short, redacted one-line statement of why the model chose the call. A real LLM can word it
differently each run, so rehearse once. If a finding is missing, use **Re-review anyway**.

## 4. Human in the loop (1 min)

Show that nothing has appeared on PR #16 on GitHub. Then click **Publish to GitHub** (needs a write token).
One `COMMENT` review with inline comments appears. Click Publish again to show it posts only once.

## 5. Follow-up review (4 min)

Push a second commit that fixes the key and adds a new issue:

```bash
git checkout demo/pr-discounts
```

In `sample_app/showcase/discounts.py`:
- replace the literal with `PROMO_API_KEY = os.environ.get("PROMO_API_KEY", "")` and add `import os`
- append `def tag_all(items, tags=[]):` that appends to `tags` and returns it

```bash
git commit -am "Load promo key from env; add tag_all" && git push
```

Submit PR #16 again in the UI. Only the new commits are reviewed, and the report splits findings into:
- **Resolved:** the hard-coded key
- **Still open:** the empty-list division and the swallowed exception
- **New:** the mutable default

Publish again: only findings not already posted are sent. Follow-ups work in the web UI and API; the CLI always runs fresh.

## 6. Stored-review cache (1 min)

Submit the same PR URL with no new commit. It returns instantly with `cached: true` and makes no LLM call. Use
**Re-review anyway** to force a fresh run. Open **Reviewed PRs** to show the review counts.

## 7. Safety and evals (optional, 2 min)

- Input gate: `python -m samples.run_demo rejected`
- Offline tests: `pytest` (no network; a guard fails any test that opens a connection)
- Live eval: `RUN_LIVE_EVALS=1 python -m evals.run_evals` (recall on known issues, false-positive rate)
- Prompt-injection posture: see the README paragraph of that name

## Tips

- Keep the offline demo (step 1) as a fallback if the API or network fails.
- Clean up afterwards: close #16 and #17 without merging, then delete `demo/showcase-base`.
