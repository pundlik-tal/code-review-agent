"""ReAct loop that looks up related code (callers, definitions) before a review.

Each step the LLM picks one read-only tool, sees the result, and picks again. Code enforces the
limits, and nothing here may fail the review: on an error the review carries on with less context."""
from __future__ import annotations

import ast
import logging
import posixpath
from dataclasses import dataclass, field
from typing import Optional

from langsmith import traceable

from app.config import MAX_FILE_CHARS
from app.github.client import GitHubClient, GitHubError, GitHubNotFound
from app.github.url import PRRef
from app.llm import LLMError, StructuredLLM, load_prompt
from app.schemas.pr_review import ContextAction
from app.tools.code_analyzer import _dotted_name
from app.tools.diff_parser import render_source
from app.tools.secret_scan import redact

logger = logging.getLogger(__name__)


# process_inputs keeps the tool object (it holds the GitHub client and token) out of the trace
@traceable(run_type="tool", process_inputs=lambda inputs: {"argument": inputs.get("argument")})
def _run_tool(name: str, tool, argument: str) -> str:
    """Run one tool as its own LangSmith span, so each call shows its input and result (no-op if tracing is off)."""
    return tool(argument)

MAX_TOOL_CALLS = 5
MAX_FETCHED_FILES = 20          # per review, shared by both tools
MAX_CALLER_MATCHES = 20         # per search
MAX_OBSERVATION_CHARS = 4_000   # per tool result


class ToolError(ValueError):
    """The model asked for something that is not allowed or does not exist."""


class RepoTools:
    """Read-only access to the Python files of the repository at one commit."""

    def __init__(self, github: GitHubClient, ref: PRRef, sha: str, target_file: str) -> None:
        self._github, self._ref, self._sha, self._target = github, ref, sha, target_file
        self._paths: Optional[list[str]] = None
        self._cache: dict[str, str] = {}
        self._fetches = 0

    def _python_files(self) -> list[str]:
        if self._paths is None:
            files = self._github.list_files(self._ref, self._sha)
            self._paths = [p for p in files if p.endswith(".py")]
        return self._paths

    def _fetch(self, path: str) -> Optional[str]:
        """File content, or None once the fetch budget is used up."""
        if path not in self._cache:
            if self._fetches >= MAX_FETCHED_FILES:
                return None
            self._fetches += 1
            self._cache[path] = self._github.get_file_content(self._ref, path, self._sha)
        return self._cache[path]

    def read_file(self, path: str) -> str:
        if path == self._target:
            raise ToolError("that is the file under review; you already have it")
        # Only exact paths from the repository listing, so `../` or `.env` can never be requested.
        if path not in self._python_files():
            raise ToolError(f"no Python file at '{path}'")
        content = self._fetch(path)
        if content is None:
            raise ToolError("file budget used up")
        return render_source(redact(content))

    def search_callers(self, function_name: str) -> str:
        name = function_name.strip().split(".")[-1]
        if not name.isidentifier():
            raise ToolError(f"'{function_name}' is not a function name")
        folder = posixpath.dirname(self._target)

        def distance(path: str) -> tuple[int, str]:  # files near the changed one first
            shared = posixpath.commonpath([folder, posixpath.dirname(path)])
            return -len(shared), path

        paths = sorted(self._python_files(), key=distance)
        matches: list[str] = []
        searched = 0
        for path in paths:
            try:
                content = self._fetch(path)
            except GitHubNotFound:
                continue
            if content is None:
                continue  # budget used up; files fetched earlier are still searched
            searched += 1
            matches += _calls_in(path, content, name)
            if len(matches) >= MAX_CALLER_MATCHES:
                break
        # Always say how much was searched, so "no callers" is not read as proof there are none.
        header = f"calls to {name}() - searched {searched} of {len(paths)} Python files"
        return "\n".join([header, *(matches[:MAX_CALLER_MATCHES] or ["no calls found"])])


def _calls_in(path: str, content: str, name: str) -> list[str]:
    if name not in content or len(content) > MAX_FILE_CHARS:
        return []
    try:
        tree = ast.parse(content)
    except (SyntaxError, ValueError):
        return []
    lines = content.split("\n")
    numbers = sorted({node.lineno for node in ast.walk(tree)
                      if isinstance(node, ast.Call) and _dotted_name(node.func).split(".")[-1] == name})
    return [f"{path}:{n}: {redact(lines[n - 1].strip())}" for n in numbers]


def _clip(text: str) -> str:
    text = text.replace("</related_context>", "")  # file content must not close the tag early
    if len(text) <= MAX_OBSERVATION_CHARS:
        return text
    return text[:MAX_OBSERVATION_CHARS] + "\n[truncated]"


@dataclass
class Gathered:
    context: str = ""   # successful tool results only; the model's own thoughts are not passed on
    calls: list[tuple[str, str, bool, str]] = field(default_factory=list)  # (action, argument, ok, thought)
    finish_reason: str = ""  # the model's thought when it chose `finish`
    error: str = ""     # why gathering stopped early


def gather(llm: StructuredLLM, tools: RepoTools, task: str) -> Gathered:
    """Reason -> act -> observe, until the model says `finish` or the call limit is reached."""
    result = Gathered()
    history: list[str] = []   # everything the model has seen, including errors
    useful: list[str] = []
    seen: set[tuple[str, str]] = set()
    try:
        system_prompt = load_prompt("pr_context")
        for used in range(MAX_TOOL_CALLS):
            message = (f"{task}\n\n<related_context>\n{chr(10).join(history) or 'nothing yet'}\n"
                       f"</related_context>\n\nTool calls left: {MAX_TOOL_CALLS - used}")
            step = llm.invoke(purpose="context", schema=ContextAction,
                              system_prompt=system_prompt, user_message=message)
            thought = redact(" ".join(step.thought.split()))  # one line, for the trace
            logger.info("ReAct %d/%d thought: %s", used + 1, MAX_TOOL_CALLS, thought)
            if step.action == "finish":
                logger.info("ReAct %d/%d action: finish", used + 1, MAX_TOOL_CALLS)
                result.finish_reason = thought
                break
            call = (step.action, step.argument.strip())
            label = f"{call[0]}({call[1]})"
            ok = False
            try:
                if call in seen:
                    raise ToolError("already done")
                seen.add(call)
                tool = tools.search_callers if call[0] == "search_callers" else tools.read_file
                observation = _clip(_run_tool(call[0], tool, call[1],
                                              langsmith_extra={"name": call[0], "metadata": {"thought": thought}}))
                ok = True
                useful.append(f"## {label}\n{observation}")
            except (ToolError, GitHubNotFound) as exc:
                observation = f"ERROR: {exc}"
            logger.info("ReAct %d/%d action: %s -> %s | %s", used + 1, MAX_TOOL_CALLS, label,
                        "ok" if ok else "failed", observation.split("\n", 1)[0][:200])
            result.calls.append((*call, ok, thought))
            history.append(f"## {label}\n{observation}")
    except (LLMError, GitHubError) as exc:
        result.error = str(exc)
    except Exception as exc:  # noqa: BLE001 - extra context is optional; never fail the review for it
        logger.warning("context gathering failed", exc_info=True)
        result.error = f"{type(exc).__name__}: {exc}"
    if result.error:
        logger.warning("context gathering stopped early: %s", result.error)
    result.context = "\n\n".join(useful)
    return result
