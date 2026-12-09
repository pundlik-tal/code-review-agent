# Sample PRs: how the agent behaves

Four sample pull requests, served from memory (no GitHub, no network, never published), run through the
**real** graph. By default the LLM is a script, so the output is identical on every run; `--live` sends the
same PRs to your configured LLM.

```bash
python -m samples.run_demo                 # all four, offline
python -m samples.run_demo two_pass        # one sample
python -m samples.run_demo --live security # real LLM (needs a key in .env)
python -m samples.run_demo --json clean    # full report including the execution trace
```

| Sample | PR | What it shows | Result |
|---|---|---|---|
| `security` | #101 SQL string building + hard-coded key | Code finds the secret **before any LLM call**. The LLM proposes 4 candidates; 1 has an impossible line (dropped by code), 1 is a style nit (rejected by the verifier), 1 duplicates the secret (merged). | 2 critical, 3 LLM calls, 1 pass |
| `two_pass` | #102 N+1 query + swallowed exception | The evaluator reports an unexamined area, code decides to loop, and pass 2 is told to focus on that gap. | 1 high + 1 medium, 6 LLM calls, 2 passes |
| `clean` | #103 pure refactor | False-positive guard: both LLM candidates are removed (verifier + confidence threshold). | no issues, 3 LLM calls, 1 pass |
| `rejected` | #104 two `.py` files changed | Input gate: rejected in 3 steps, **0 LLM calls**. | `invalid_input` |

## 1. When are agents and tools invoked, and by what criteria?

There is one LLM, used in three roles (reviewer, verifier, evaluator), each with its own versioned prompt in
`app/prompts/`. In these samples the LLM has **no tools**: every tool call is made by graph code in a fixed
order. The "how" column of the trace shows which is which. (The optional `GATHER_CONTEXT` step, off by default
and not used here, lets the LLM choose read-only lookups before reviewing; see the main README.)

| Step | How | Runs when |
|---|---|---|
| `validate_pr_url` | code | always; bad URL ends the run |
| `fetch_pr_details`, `fetch_pr_diff` | GitHub API tool | URL valid. Ends the run unless the PR has exactly one changed `.py` file under the size limit |
| `analyze_changes` | code (diff parser, AST, secret scan) | a file was selected. Secret hits and syntax errors become findings with **no LLM** |
| `review_changes` | LLM (reviewer) | always after analysis, then again only if routing says so |
| `verify_findings` | code, then LLM (verifier) | code first: drop lines not in the file, demote lines outside the diff. The verifier runs **only if** candidates survive. Then drop confidence < 0.6 |
| `evaluate_review` | LLM (evaluator) | after every verify |
| `route_decision` | code | after every evaluate (see below) |
| `aggregate_findings` | code | dedupe, keep the worst severity, sort |

Another review pass happens only when **all four** hold (`app/graph/pr_routing.py`): the evaluator says
`needs_another_pass`, it listed at least one gap, the pass budget is not spent, and the last pass added at least
one new verified finding.

## 2. How many iterations?

Maximum **2 review passes** (`max_review_passes`, `--max-passes`). Observed: `security` 1, `two_pass` 2,
`clean` 1, `rejected` 0. Each pass costs 3 LLM calls (review, verify, evaluate; verify is skipped when nothing
survives the code filters), so a run costs 3 to 6 calls. The budget is enforced twice: in `decide()` and again in
the conditional edge, with LangGraph's recursion limit as a final backstop. Failed or invalid LLM output is retried once.

## 3. How is it deterministic?

Everything except the LLM's wording is plain code: the PR gate, diff and line-number parsing, AST and secret
scanning, line anchoring, confidence threshold, de-duplication, ordering, severity-to-verdict mapping and all
routing. The LLM is boxed in: temperature 0, output validated against Pydantic schemas (1 retry, then a clear
error), the reviewed file is pinned (it cannot redirect findings), and every claim is re-checked by code and a
second prompt. Prompts are versioned and the version is checked at load time.

Honest limit: at temperature 0 a real LLM can still vary between runs. Scripted mode is exactly repeatable and
`tests/test_samples.py` guards it; `--live` shows real behaviour.

## 4. What pattern is this?

An explicit **state-machine workflow** (LangGraph `StateGraph`), not a free-roaming tool-calling agent:

```
validate -> fetch PR -> fetch diff -> analyze (tools) -> review (LLM) -> verify (code + LLM)
                                                              ^                    |
                                                              |              evaluate (LLM)
                                                              |                    |
                                                              +-- route (code) <---+--> aggregate -> finalize
```

Patterns in use: **fail-fast gates** (invalid input stops early), **tools before LLM** (deterministic findings
seeded first), **generator-verifier** (reviewer proposes, a skeptical verifier removes false positives),
**evaluator-optimizer loop** (the evaluator's gaps steer the next pass), **code-owned routing** with a hard
budget, and **human-in-the-loop** for the one outward-facing action (publishing needs an explicit click).
