"""Read-only Everything_Mew MCP tools and optional FastMCP registration."""

from __future__ import annotations

from importlib import import_module
from typing import Any

from .adapters import EverythingAdapter, select_adapter
from .contracts import BROAD_RESULT_THRESHOLD, HARD_LIMIT, SearchBatch, SortName, clamp_limit, path_first_items
from .errors import BackendUnavailableError, EverythingMcpError
from .query import is_safe_query, unknown_function_note
from .policy import SearchPolicy
from .syntax import syntax_help

TOOL_NAMES = ("everything_status", "everything_count", "everything_search", "everything_syntax_help")
TOOL_ANNOTATIONS: dict[str, dict[str, bool]] = {
    name: {"readOnlyHint": True, "destructiveHint": False} for name in TOOL_NAMES
}


def everything_status(adapter: EverythingAdapter | None = None) -> dict[str, Any]:
    try:
        selected = adapter or select_adapter()
    except ValueError as exc:
        return {"everythingRunning": False, "backend": "none", "notes": [str(exc)], **_failure("configuration_error", exc)}
    return selected.status().to_tool_result()


def _failure(code: str, message: object) -> dict[str, Any]:
    """Mark a payload as a failed tool call so transports publish isError=true."""
    return {"error": {"code": code, "message": str(message)}}


def _policy(policy: SearchPolicy | None) -> SearchPolicy:
    return policy or SearchPolicy.from_env()


def everything_count(
    query: str,
    scope: str | None = None,
    adapter: EverythingAdapter | None = None,
    policy: SearchPolicy | None = None,
) -> dict[str, Any]:
    if is_broad_query(query, scope):
        return {
            "count": None,
            "tooBroad": True,
            "recommendation": "refine with a path, filename, extension, date, or size before searching",
        }
    try:
        active_policy = _policy(policy)
        denial = active_policy.denial_reason(scope)
        if denial:
            return {"count": None, "tooBroad": False, "denied": True, "recommendation": denial, **_failure("denied", denial)}
        selected = adapter or select_adapter()
    except ValueError as exc:
        return {"count": None, "tooBroad": False, "recommendation": str(exc), **_failure("configuration_error", exc)}
    scoped = bool(scope and scope.strip())
    try:
        if scoped:
            batch = selected.search(query=query, scope=scope, limit=HARD_LIMIT)
            hits = batch.hits if isinstance(batch, SearchBatch) else batch
            count = sum(active_policy.allows_path(hit.path, scope) for hit in hits[:HARD_LIMIT])
        else:
            count = selected.count(query=query, scope=scope)
    except BackendUnavailableError as exc:
        return {"count": None, "tooBroad": False, "recommendation": str(exc), **_failure("backend_unavailable", exc)}
    except EverythingMcpError as exc:
        return {"count": None, "tooBroad": False, "recommendation": str(exc), **_failure("query_failed", exc)}
    too_broad = count > BROAD_RESULT_THRESHOLD
    result: dict[str, Any] = {
        "count": count,
        "tooBroad": too_broad,
        "recommendation": "refine query before search" if too_broad else "search",
    }
    if scoped:
        result["countIsLowerBound"] = True
        result["recommendation"] = "refine the query or use everything_search for permitted paths"
    hint = unknown_function_note(query) if count == 0 else None
    if hint:
        result["notes"] = [hint]
    return result


def everything_search(
    query: str,
    scope: str | None = None,
    limit: int | None = None,
    sort: SortName = "name",
    metadata: bool = False,
    adapter: EverythingAdapter | None = None,
    policy: SearchPolicy | None = None,
) -> dict[str, Any]:
    safe_limit = clamp_limit(limit)
    if is_broad_query(query, scope):
        return {
            "countReturned": 0,
            "truncated": False,
            "tooBroad": True,
            "recommendation": "call everything_count after adding path, filename, extension, date, or size filters",
            "items": [],
        }
    empty: dict[str, Any] = {"countReturned": 0, "truncated": False}
    try:
        active_policy = _policy(policy)
        denial = active_policy.denial_reason(scope, metadata)
        if denial:
            return {**empty, "denied": True, "recommendation": denial, "items": [], **_failure("denied", denial)}
        selected = adapter or select_adapter()
    except ValueError as exc:
        return {**empty, "items": [], "notes": [str(exc)], **_failure("configuration_error", exc)}
    try:
        search_result = selected.search(query=query, scope=scope, limit=safe_limit + 1, sort=sort, metadata=metadata)
    except BackendUnavailableError as exc:
        return {**empty, "items": [], "notes": [str(exc)], **_failure("backend_unavailable", exc)}
    except EverythingMcpError as exc:
        return {**empty, "items": [], "notes": [str(exc), syntax_help()], **_failure("query_failed", exc)}
    total_count: int | None = None
    if isinstance(search_result, SearchBatch):
        hits = list(search_result.hits)
        notes = search_result.notes
        # An indexed scope is a prefilter. The adapter total cannot account for
        # the path policy, including hits beyond the fetched window.
        if not (scope and scope.strip()):
            total_count = search_result.total_count
    else:
        hits = search_result
        notes = ()
    hits = [hit for hit in hits if active_policy.allows_path(hit.path, scope)]
    truncated = len(hits) > safe_limit
    visible = hits[:safe_limit]
    result: dict[str, Any] = {
        "countReturned": len(visible),
        "truncated": truncated,
        "items": path_first_items(visible, metadata),
    }
    if total_count is not None:
        result["totalCount"] = total_count
    if safe_limit == HARD_LIMIT and truncated:
        result["recommendation"] = "result hard cap reached; refine by path, filename, extension, date, or size"
    hint = unknown_function_note(query) if not visible and not total_count else None
    if hint:
        notes = (*notes, hint)
    if notes:
        result["notes"] = list(notes)
    return result


def everything_syntax_help(topic: str | None = None) -> str:
    return syntax_help(topic)


def is_broad_query(query: str | None, scope: str | None = None) -> bool:
    return not is_safe_query((query or "").strip(), scope)


def create_mcp() -> Any:
    try:
        fastmcp_module = import_module("fastmcp")
    except ImportError as exc:
        raise RuntimeError("FastMCP is not installed. Install everything-mew[server] to run the MCP server.") from exc

    FastMCP = getattr(fastmcp_module, "FastMCP")
    mcp = FastMCP("Everything_Mew")
    _register_tool(mcp, _mcp_everything_status, "everything_status")
    _register_tool(mcp, _mcp_everything_count, "everything_count")
    _register_tool(mcp, _mcp_everything_search, "everything_search")
    _register_tool(mcp, _mcp_everything_syntax_help, "everything_syntax_help")
    return mcp


def _mcp_everything_status() -> dict[str, Any]:
    return everything_status()


def _mcp_everything_count(query: str, scope: str | None = None) -> dict[str, Any]:
    return everything_count(query=query, scope=scope)


def _mcp_everything_search(
    query: str,
    scope: str | None = None,
    limit: int | None = None,
    sort: SortName = "name",
    metadata: bool = False,
) -> dict[str, Any]:
    return everything_search(query=query, scope=scope, limit=limit, sort=sort, metadata=metadata)


def _mcp_everything_syntax_help(topic: str | None = None) -> str:
    return everything_syntax_help(topic=topic)


def _register_tool(mcp: Any, func: Any, name: str) -> None:
    annotations = TOOL_ANNOTATIONS[name]
    try:
        mcp.tool(name=name, annotations=annotations)(func)
    except TypeError:
        try:
            mcp.tool(name=name)(func)
        except TypeError as exc:
            raise RuntimeError("FastMCP tool registration requires support for explicit tool names.") from exc


def main() -> None:
    create_mcp().run()


if __name__ == "__main__":
    main()
