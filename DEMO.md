# Demo guide: agentic patterns in the PR review agent

About 20 minutes. You show three things side by side: the **web UI** (findings and the Agent trace panel), the
**server console** (step-by-step logs) and **LangSmith** (the run as a tree, with each tool call as its own span).

Demo PRs, all against the throwaway base branch `demo/showcase-base` (do not merge them):

| PR | Branch | Purpose |
|---|---|---|
| #18 | `demo/pr-orders-overhaul` | Main demo: ReAct over several callers, many candidates for the critic, and a likely second pass |
| #17 | `demo/pr-clean-refactor` | Clean refactor: false-positive guard (the context agent has nothing to look up here) |
| #16 | `demo/pr-discounts` | Smaller alternative with one caller |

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

## 3. Main demo: PR #18, all patterns in one run (8 min)

In the UI, submit `https://github.com/pundlik-tal/code-review-agent/pull/18`. Watch the server console while it runs,
then open the **Agent trace** panel under the findings.

| Trace step | What to say | Pattern |
|---|---|---|
| `validate_pr_url`, `fetch_*` | The gate allows exactly one `.py` file. | Fail-fast gate |
| `analyze_changes` | The hard-coded `PAYMENT_API_KEY` is reported as critical. No LLM was called. | Tools before the LLM |
| `gather_context` | Expect `search_callers(calculate_total)` and `search_callers(get_customer)`, then `read_file` on some of `invoice_service.py`, `checkout_service.py`, `exporter.py`, `notifications.py`. Each call shows the model's reason. Cap: 5 calls. | ReAct (reason, act, observe) |
| `review_changes` | Findings such as "`calculate_total` now returns a dict but `checkout_service.py` compares it with a number" exist only because of the context step. | Context-aware review |
| `verify_findings` | Code drops bad lines first. Then a skeptical LLM confirms, adjusts or rejects each candidate. | Generator and critic |
| `evaluate_review`, `route_decision` | The evaluator may report gaps (SQL string, division by zero, mutable default, swallowed exception, float equality, unclosed file). Code, not the LLM, decides on a second pass. | Reflection loop, code-owned budget (max 2) |
| `aggregate_findings`, `finalize_review` | De-duplicate, sort, verdict `changes_requested`. | Deterministic routing |

**Server console.** Each graph step logs `step N <node> (<kind>, pass P, T ms): <detail>`. Each ReAct round logs
`ReAct n/5 thought: ...` and then `ReAct n/5 action: search_callers(x) -> ok | <first line of the result>`.

**LangSmith.** Open the run: LLM calls appear per agent, and each context tool call is its own tool span under
`gather_context`, with the argument as input, the result as output, and the model's `thought` in its metadata.

The thought is a short, redacted one-line statement of why the model chose the call. A real LLM can word it
differently each run, so rehearse once. If a finding is missing, use **Re-review anyway**.

### 3b. Show adaptive thinking (Anthropic only, optional)

Add to `.env` and restart the server: `LLM_THINKING=summarized` and `LLM_EFFORT=high`.

- Server console: each LLM call logs `LLM <purpose> thinking: <summary>` before its result.
- LangSmith: open an `llm:context` or `llm:review` span and look for thinking blocks in its output; compare
  `output_tokens` between runs.
- Compare behaviour, not one run: review #17 (trivial) and #18 (hard) with the same settings, then #18 with
  `LLM_EFFORT=low` and `high`. Compare thinking length, number of ReAct tool calls, findings, passes and latency.

The summary is the model's own account, not the raw chain of thought, and it varies between runs.

## 4. Human in the loop (1 min)

Show that nothing has appeared on PR #18 on GitHub. Then click **Publish to GitHub** (needs a write token).
One `COMMENT` review with inline comments appears. Click Publish again to show it posts only once.

## 5. Follow-up review (4 min)

Push a second commit that fixes the key and adds a new issue:

```bash
git checkout demo/pr-orders-overhaul
```

In `sample_app/showcase/orders.py`:
- replace the literal with `PAYMENT_API_KEY = os.environ.get("PAYMENT_API_KEY", "")` and add `import os`
- fix `find_orders` to use a `?` placeholder
- append `def tag_all(items, tags=[]):` that appends to `tags` and returns it

```bash
git commit -am "Load key from env; parameterise find_orders; add tag_all" && git push
```

Submit PR #18 again in the UI. Only the new commits are reviewed, and the report splits findings into:
- **Resolved:** the hard-coded key and the SQL string
- **Still open:** the division by zero, swallowed exception, float equality and unclosed file
- **New:** the mutable default in `tag_all`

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
- Clean up afterwards: close #16, #17 and #18 without merging, then delete `demo/showcase-base`.
