# Code Review Agent (LangGraph + LangSmith)

An iterative Python code-review agent. It analyzes code, has an LLM review it, generates a fix,
validates the fix by actually running trusted tests, evaluates the result, and loops until the
quality bar is met or the iteration budget is spent. Runs locally from the command line.

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows   (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
copy .env.example .env            # set LLM_PROVIDER + that provider's API key (and LANGSMITH_API_KEY for tracing)
pip install langchain-anthropic   # only if you use a provider other than OpenAI, see below
```

Python 3.11+. Tested with langgraph 1.3, langsmith 0.16, pydantic 2.14.

## LLM providers

The agent is provider-agnostic: it only uses LangChain's `with_structured_output`. Pick a provider in `.env`:

| `LLM_PROVIDER` (aliases) | Package to install | Key variable | Default model |
|---|---|---|---|
| `openai` (`chatgpt`) | `langchain-openai` | `OPENAI_API_KEY` | `gpt-4o-mini` |
| `anthropic` (`claude`) | `langchain-anthropic` | `ANTHROPIC_API_KEY` | `claude-sonnet-5-5` |
| `google` (`gemini`) | `langchain-google-genai` | `GOOGLE_API_KEY` | `gemini-3.5-flash-lite` (verified live) |
| `mistral` | `langchain-mistralai` | `MISTRAL_API_KEY` | `mistral-small-latest` |
| `openrouter` | `langchain-openai` | `OPENROUTER_API_KEY` | `meta-llama/llama-3.3-70b-instruct:free` |
| `ollama` (local) | `langchain-ollama` | none | `llama3.1` |

Set `LLM_MODEL` to choose a model explicitly (recommended; defaults are only a starting point and may go stale).
`OPENAI_MODEL` still works as a fallback for OpenAI. Only the selected provider's key is required, and a missing
package produces an `pip install ...` hint. All provider packages are listed in `requirements-providers.txt`.

Adding another provider (e.g. Groq, Bedrock) means adding one entry to `app/providers.py`: module, class, key variable and constructor kwargs.
Use a model that supports structured output / tool calling; small local models often produce invalid structured output (the app retries once, then reports an error).

## Run

```bash
python -m app.main --sample average        # the demo: empty-list division by zero
python -m app.main --sample multi_issue    # several genuine issues (eval, mutable default, ZeroDivision)
python -m app.main --file my.py --function my_func --tests my_tests.json
python -m app.main --sample average --json # machine-readable final response
pytest                                     # unit tests, no network, no API key needed
```

`my_tests.json` is a list of trusted cases:
`{"name": "empty", "args": [[]], "kwargs": {}, "expect": {"returns": 20}}` where `expect` is one of
`{"returns": v}`, `{"raises": "ValueError"}`, `{"not_raises": "ZeroDivisionError"}`.
Without tests, a result is validated for syntax only and is **never labelled verified**.

## Configuration (`.env`)

| Variable | Meaning |
|---|---|
| `LLM_PROVIDER` | `openai` (default), `anthropic`, `google`, `mistral`, `ollama`; see above. |
| `LLM_MODEL` | Optional model name; defaults per provider. |
| `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` / `GOOGLE_API_KEY` / `MISTRAL_API_KEY` | The selected provider's key is required; startup fails with a message naming the exact variable. |
| `LANGSMITH_TRACING` | `true`/`false`. If `true` but no key is set, tracing is disabled with a warning. |
| `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT` | LangSmith credentials / project (default `code-review-agent-demo`). |
| `APP_ENV` | Optional label sent as trace metadata (default `local`). |

Fixed in `app/config.py`: max iterations 3, target score 85, LLM timeout 60 s, 1 LLM retry, sandbox timeout 5 s.

## Architecture

### System context

How the pieces fit together: the CLI drives a LangGraph workflow; nodes call either the LLM (structured output)
or deterministic tools; the sandbox is the only place candidate code is executed.

```mermaid
flowchart LR
    User([Developer]) -->|"--file / --sample<br/>--function, --tests"| CLI["CLI<br/>app/main.py"]
    CLI -->|initial state| Graph

    subgraph Graph["LangGraph workflow (app/graph)"]
        direction TB
        Nodes["Nodes<br/>analyze · review · fix · validate · evaluate · finalize"]
        Router["routing.py<br/>stop / continue"]
        Scoring["scoring.py<br/>rubric → score + hard caps"]
        Nodes --> Scoring
        Nodes --> Router
        Router -->|loop| Nodes
    end

    subgraph Agents["LLM agents (app/agents)"]
        Reviewer["reviewer"]
        Fixer["fix_generator"]
        Evaluator["evaluator"]
    end

    subgraph Tools["Deterministic tools (app/tools)"]
        Analyzer["code_analyzer<br/>AST + security flags"]
        Validator["validator"]
        Comparator["code_comparator"]
    end

    Sandbox[["Sandbox child process<br/>python -I, restricted builtins,<br/>import allow-list, 5 s timeout"]]
    LLM[("LLM provider<br/>OpenAI · Anthropic · Google<br/>Mistral · OpenRouter · Ollama")]
    LS[("LangSmith<br/>traces + eval experiments")]
    Prompts[/"app/prompts<br/>versioned .txt"/]
    Schemas[/"app/schemas<br/>Pydantic models"/]

    Nodes --> Agents
    Nodes --> Tools
    Agents -->|"with_structured_output<br/>(1 retry, 60 s timeout)"| LLM
    Agents -.-> Prompts
    Agents -.-> Schemas
    Validator -->|"run trusted tests"| Sandbox
    Graph -.->|"trace spans, metadata"| LS
    Graph -->|final_response| CLI
    CLI -->|"report / --json"| User

    classDef llm fill:#fff3cd,stroke:#b8860b,color:#000;
    classDef det fill:#d1e7dd,stroke:#2e7d32,color:#000;
    classDef risk fill:#f8d7da,stroke:#c62828,color:#000;
    class Reviewer,Fixer,Evaluator llm;
    class Analyzer,Validator,Comparator,Router,Scoring det;
    class Sandbox risk;
```

Yellow = LLM-backed, green = deterministic, red = executes untrusted code.

### Workflow graph

```mermaid
flowchart TD
    START([START]) --> analyze["analyze_code<br/><i>AST + baseline tests on original</i>"]
    analyze -->|syntax error| finalize
    analyze --> review["review_code<br/><i>LLM → ReviewResult</i>"]
    review -->|LLM error| finalize
    review --> generate["generate_fix<br/><i>LLM → FixResult</i><br/>(skipped if nothing open)"]
    generate -->|LLM error| finalize
    generate --> validate["validate_code<br/><i>syntax + tests in sandbox<br/>+ AST security flags</i>"]
    validate --> evaluate["evaluate_fix<br/><i>LLM rubric → deterministic score</i>"]
    evaluate -->|LLM error| finalize
    evaluate --> route{"route_decision<br/><i>pure Python</i>"}
    route -->|"improve &amp; iteration &lt; max"| generate
    route -->|"accepted<br/>max iterations<br/>no progress<br/>nothing actionable"| finalize
    finalize["finalize<br/><i>best validated code + report</i>"] --> END([END])

    classDef llm fill:#fff3cd,stroke:#b8860b,color:#000;
    classDef err fill:#f8d7da,stroke:#c62828,color:#000;
    class review,generate,evaluate llm;
    class finalize err;
```

Any LLM failure in review / generate / evaluate jumps straight to `finalize` with status `error`.

### Sequence diagram

One run that needs two iterations (the first fix regresses or leaves a finding open, the second is accepted).

```mermaid
sequenceDiagram
    autonumber
    actor U as Developer
    participant CLI as CLI (main.py)
    participant G as LangGraph
    participant T as Tools (analyzer / validator)
    participant SB as Sandbox process
    participant L as LLM provider
    participant LS as LangSmith

    U->>CLI: --sample average (or --file/--function/--tests)
    CLI->>CLI: load .env, pick provider, validate key
    CLI->>G: invoke(initial state, recursion_limit)
    activate G
    G-->>LS: open trace "code-review-agent" + metadata

    rect rgb(235, 245, 255)
    Note over G,SB: analyze_code
    G->>T: analyze_python_code(original)
    T-->>G: AST facts, security flags
    G->>T: run_code_checks(original, tests)
    T->>SB: spawn python -I, run trusted tests
    SB-->>T: baseline results (e.g. 3/4 pass)
    T-->>G: ground truth
    end

    alt syntax error in original
        G->>G: finalize (status: syntax_error)
    else parses OK
        G->>L: review_code → ReviewResult
        L-->>G: findings (ids, severity)

        loop until route_decision says stop (max 3 iterations)
            G->>L: generate_fix → FixResult
            L-->>G: complete corrected source
            G->>T: compare_code_versions
            G->>T: validate_code (syntax, tests, AST flags)
            T->>SB: run tests on candidate
            SB-->>T: pass/fail per case
            T-->>G: validation report
            G->>L: evaluate_fix → rubric + resolved findings
            L-->>G: rubric scores
            G->>G: scoring.py: score + hard caps
            G->>G: routing.py: accept / stop / improve
            opt candidate passes validation and beats best score
                G->>G: update best_code
            end
            opt regression
                G->>G: revert current_code to best_code
            end
        end
    end

    Note over G,L: Any LLM failure (after 1 retry) short-circuits to finalize with status "error"
    G->>G: finalize: best validated code + report + metrics
    G-->>LS: close trace (iterations, scores, tokens, seconds)
    deactivate G
    G-->>CLI: final_response
    CLI-->>U: report (or --json)
```

| Node | What it does | Tool / LLM |
|---|---|---|
| `analyze_code` | AST analysis; runs trusted tests on the *original* code as ground truth | `analyze_python_code`, `run_code_checks` |
| `review_code` | Structured findings (`ReviewResult`) | LLM |
| `generate_fix` | Complete corrected source (`FixResult`); skipped if nothing is open | LLM, `compare_code_versions` |
| `validate_code` | Syntax + tests in a restricted child process; AST security flags | `run_code_checks`, `analyze_python_code` |
| `evaluate_fix` | LLM rubric assessment, then deterministic scoring/gating | LLM |
| `route_decision` | Pure-Python stop/continue decision | none |
| `finalize` | Best validated code + report | none |

Key design points:

- **Scoring and stopping are separate.** `graph/scoring.py` turns the LLM's rubric (correctness 30, bug
  prevention 25, quality 15, security 15, readability 15) into a score and applies hard caps: failed
  mandatory validation → ≤59, unresolved critical → ≤69, unresolved high → ≤84. `graph/routing.py`
  decides to stop on: accepted (tests pass, no critical, score ≥ 85), max iterations, no progress
  (identical or previously seen candidate, or same open findings with no score gain), or nothing actionable.
  A high LLM score or an LLM `accept` can never override a failed test or an open critical finding.
- **Deterministic security signals.** `eval`/`exec`/`os.system`/`pickle.loads`… found by AST in a
  candidate become critical findings (`AST-<call>`) regardless of what the LLM says.
- **Findings default to unresolved.** A finding counts as resolved only if the evaluator says so and no
  deterministic signal contradicts it.
- **Best candidate is preserved.** Only candidates that pass mandatory validation can become `best_code`,
  and only a strictly higher score replaces it. After a regression, `current_code` reverts to `best_code`.
- **Bounded.** Explicit `iteration < max_iterations` check in the router *and* in the conditional edge;
  LangGraph's `recursion_limit` (`6 + 4*max_iterations + 5`) is a further backstop (a hit is reported as an
  error, not a crash).
- **Original code is never overwritten**; nodes return only the keys they change.
- **Reporting.** The report separates tool-verified facts (tests passed) from LLM-assessed resolutions and
  unverified recommendations. If no candidate passes validation, `best_validated_code` is `null` and
  the report says so.

## Sample

Input: `calculate_average` from the task. Tests: `[10,20,30]→20`, `[]→no ZeroDivisionError`,
`[-10,-20,-30]→-20`, `[10]→10`. Baseline: 3/4 pass; the empty list raises `ZeroDivisionError`.

Illustrative output (produced by running the real graph and tools with a *scripted* LLM, as no API key
was available here, so the findings text and scores are what the script supplied; with a live model they will differ):

```
CODE REVIEW REPORT   status: accepted   iterations: 1   final score: 96
VERIFIED (by the validation tool):
  [x] best candidate passed syntax check and 4/4 trusted tests
Issues identified (1):
  - [high] F1: Division by zero when `numbers` is empty
Issues remaining (0):
Iteration history:
  #1: score 96, tests 4/4, open 0, -> finalize (accepted)
--- BEST VALIDATED CODE ---
def calculate_average(numbers):
    if not numbers:
        raise ValueError("numbers must not be empty")
    return sum(numbers) / len(numbers)
```

This sample usually needs one iteration; it is not forced to loop. `--sample multi_issue` is the
one more likely to need several.

## LangSmith

Set `LANGSMITH_TRACING=true`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT`, run the agent, then open
https://smith.langchain.com → Tracing → your project. Each request is one trace named `code-review-agent`:

```
code-review-agent            (metadata: agent_name, agent_version, prompt_version, environment,
 ├─ analyze_code              language, max_iterations, target_score, model; tags)
 │   ├─ analyze_python_code  (tool)      ├─ run_code_checks (tool)
 ├─ review_code → llm:review  (tokens, latency)
 ├─ generate_fix → llm:fix, compare_code_versions
 ├─ validate_code → run_code_checks, analyze_python_code
 ├─ evaluate_fix → llm:evaluate
 ├─ route_decision            (output: next_step + reason, i.e. the routing decision)
 ├─ generate_fix … (one set of nodes per extra iteration; the iteration number is in the state)
 └─ finalize                  (run metadata: iterations, initial/final score, validation failures,
                               retries, tokens, total seconds)
```

Per-node latency and token usage come from LangSmith natively; the same numbers are also in
`final_response["metrics"]`. Metadata contains no keys and no source code. Node inputs/outputs *do*
contain the code under review (state is traced); set `LANGSMITH_HIDE_INPUTS=true` and
`LANGSMITH_HIDE_OUTPUTS=true` if that is a concern. Tracing failures are logged and never break a run.

## Tests

`pytest` runs 108 tests with a scripted fake LLM; none touches the network (an autouse fixture clears keys
and disables tracing). Covered: valid code, syntax errors, division by zero, multiple issues,
fixes that pass, a regression, invalid structured responses, LLM timeouts, max iterations, no
improvement, a critical security finding, best-candidate preservation, tracing disabled, tracing unavailable
(unreachable endpoint), plus edge cases: no tests supplied (`accepted_unverified`), nothing actionable, empty/whitespace code,
unknown function under test, duplicate or unknown finding ids, router budget/cycle cases, sandbox containment (SystemExit, recursion,
huge output, blocked builtins/imports, no env secrets), and the CLI (missing key, bad inputs, end-to-end with a fake LLM).
Note the unavailable-tracing test points at a closed local port and takes a couple of seconds.

## Evals

Tests check the graph's logic with a fake LLM; **evals measure how well the real model does**. They are opt-in
(real LLM calls, cost tokens) and live in `evals/`:

```bash
python -m evals.run_evals                                   # all 7 cases
python -m evals.run_evals --cases avg_empty_list,clean_sum --json out.json
python -m evals.run_evals --pause 30                        # sleep between cases (provider rate limits)
python -m evals.run_evals --langsmith                       # also logs an experiment to LangSmith
```

Dataset (`evals/cases.py`): 5 buggy snippets (empty-list division, negatives vs. initial `0`, off-by-one slice,
mutable default, `eval` plus several issues) and 2 clean snippets, each with trusted tests and a reference fix.
Metrics per case and in aggregate (`evals/metrics.py`):

| Metric | Meaning |
|---|---|
| `bug_detection_rate` | review mentions the known bug (keyword heuristic, so a rough signal) |
| `fix_verified_rate` | best candidate passes every trusted test (tool-verified, not LLM opinion) |
| `false_positive_rate` | clean code given a high/critical finding |
| `false_success_claims` | status `accepted` without a test-verified fix; must be 0 (exit code 1 otherwise) |
| iterations / tokens / seconds / retries | cost and efficiency |
| `errored_cases` | runs that died on infrastructure errors (quota, timeout, invalid output); excluded from the rates above rather than counted as misses |

The offline suite checks the harness itself: every buggy case fails its tests, every reference fix passes, the
metrics are computed correctly, and the LangSmith evaluators run (without uploading). It does not call a model.

## Eval results (one real run, Google `gemini-3.5-flash-lite`)

| Metric | Result |
|---|---|
| Cases | 7 (5 buggy, 2 clean), 0 errored |
| Bug detection | 5/5 |
| Fix verified by trusted tests | 7/7 |
| False positives on clean code | 0/2 |
| False success claims | 0 |
| Avg iterations | 1.14 (only `multi_issue_eval` needed 2) |
| Tokens / time | 26,304 tokens, 39 s |

Read these with care: the dataset is small and fairly easy, so the model saturates it (every score 100), detection uses a
keyword heuristic, and it is a single run of one model. It shows the pipeline works end to end with a real model and that
no false success was claimed; it does not separate strong models from mediocre ones. Add harder cases before comparing models.
Google's free tier allows ~15 requests/minute, so use `--pause 30` there.

## Limitations

- **The sandbox is not a security boundary.** Candidate code runs in a separate `python -I` process with a
  scrubbed environment, an empty temp dir, restricted builtins (no `open`/`exec`/`compile`), an import
  allow-list, a wall-clock timeout, and rlimits on POSIX only (no memory/CPU/file-size limits on Windows).
  Python-level restrictions like this can be bypassed; it only suits the trusted demo inputs. For real
  untrusted code use containers/VMs. The OS-level network/filesystem isolation is *not* enforced; the
  import and builtin restrictions are what block them.
- Tests are trusted and supplied by you; the agent does not generate tests. Only functions with
  JSON-serialisable arguments/results can be tested.
- LLM review quality is model-dependent; "resolved" findings are LLM-assessed, only tests are verified.
- Live calls to **any** LLM provider and to LangSmith were **not exercised** in development
  (no credentials were available), so only the Google Gemini path was exercised live (see Eval results). Everything else, including the graph, tools, sandbox, routing and
  tracing-unavailable path, was run. For every provider I verified offline that the chat model constructs with the right arguments and accepts `with_structured_output` for our schemas; whether each provider's API accepts those schemas (OpenAI uses `function_calling`, Anthropic `json_schema`, the others their default) is unverified. Default model names are unverified.
- Single-file, single-language (Python) input; one `--function` under test.

## Layout

`app/graph` (state, workflow, routing, scoring) · `app/agents` (reviewer, fix generator, evaluator) ·
`app/tools` (analyzer, validator + `_sandbox_runner.py`, comparator) · `app/prompts` (versioned `.txt`) ·
`app/schemas/review.py` · `app/llm.py` (structured output, retries, tokens) · `app/report.py` · `app/samples.py`.

## PR review assistant

Reviews a GitHub pull request using the `gh` CLI (install and run `gh auth login` first). Uses the same
LLM provider settings as above.

```bash
python -m app.pr_main --pr owner/repo#123          # dry run: prints the review, writes nothing
python -m app.pr_main --pr https://github.com/owner/repo/pull/123 --json
python -m app.pr_main --pr owner/repo#123 --post   # submits it to GitHub
```

- Comments are checked against the real diff: a comment whose `path:line` is not a changed/context line
  in the PR is moved into the review body instead of being posted inline.
- `--post` always submits a `COMMENT` review. The assistant never approves or requests changes on GitHub;
  its verdict appears in the review text. The verdict is raised to "changes requested" if any comment is
  critical/high, regardless of what the model said.
- PR title, description and code are treated as untrusted input in the prompt (prompt-injection guard).
- Binary files, deleted files and anything over a 60k-character diff budget are skipped and listed as "not reviewed".

The single-file review/fix loop (`python -m app.main`) is unchanged.
