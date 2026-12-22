"""MCP server (stdio) with one tool, web_search, backed by the Amazon Bedrock AgentCore Web Search API
(InvokeWebSearch). It signs requests with the AWS credentials in its environment; the caller needs
bedrock-agentcore:InvokeWebSearch on arn:aws:bedrock-agentcore:<Region>:aws:tool/web-search.v1.

Run it from any MCP client (OpenCode, Claude Code, Codex) as a local server:
    python3 aws_web_search_mcp.py
Settings (environment): AWS_WEB_SEARCH_REGION or AWS_REGION (default us-east-1), AWS_WEB_SEARCH_MAX_RESULTS
(default 8), and optionally AWS_WEB_SEARCH_ACCESS_KEY_ID / _SECRET_ACCESS_KEY / _SESSION_TOKEN to use those
credentials instead of the default AWS credential chain.
"""

import os

import boto3

try:  # mcp 2.x
    from mcp.server.mcpserver import MCPServer as Server
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as Server

REGION = os.environ.get("AWS_WEB_SEARCH_REGION") or os.environ.get("AWS_REGION") or "us-east-1"
DEFAULT_RESULTS = int(os.environ.get("AWS_WEB_SEARCH_MAX_RESULTS", "8"))

mcp = Server("aws-web-search")
_client = None


def client():
    global _client
    if _client is None:
        # AWS_WEB_SEARCH_* credentials, when set, are used instead of the default chain, so the server can
        # run with search-only credentials next to a process that has others.
        keys = {k: os.environ.get(f"AWS_WEB_SEARCH_{v}") for k, v in (
            ("aws_access_key_id", "ACCESS_KEY_ID"), ("aws_secret_access_key", "SECRET_ACCESS_KEY"),
            ("aws_session_token", "SESSION_TOKEN"))}
        session = boto3.Session(**keys) if keys["aws_access_key_id"] else boto3.Session()
        _client = session.client("bedrock-agentcore", region_name=REGION)
    return _client


def format_results(results: list[dict]) -> str:
    if not results:
        return "No results."
    out = []
    for i, r in enumerate(results, 1):
        head = f"[{i}] {r.get('title') or '(no title)'}\nURL: {r.get('url') or '(no URL)'}"
        if r.get("publishedAt"):
            head += f"\nPublished: {r['publishedAt']}"
        out.append(f"{head}\n{(r.get('text') or '').strip()}")
    return "\n\n---\n\n".join(out)


@mcp.tool()
def web_search(query: str, max_results: int = DEFAULT_RESULTS, include_domains: list[str] | None = None,
               exclude_domains: list[str] | None = None) -> str:
    """Search the web (Amazon Bedrock AgentCore Web Search). Returns ranked results, each with title,
    URL, publication time when known, and a text extract from the page.

    query: what to search for, 1-200 characters.
    max_results: 1-25.
    include_domains / exclude_domains: domain names only, such as docs.aws.amazon.com; a domain also
    matches its subdomains.
    """
    request: dict = {"webSearchId": "web-search.v1", "searchQuery": query[:200],
                     "maxResults": max(1, min(25, int(max_results)))}
    domains = {k: v for k, v in (("include", include_domains), ("exclude", exclude_domains)) if v}
    if domains:
        request["filters"] = {"domainFilter": domains}
    return format_results(client().invoke_web_search(**request).get("results", []))


if __name__ == "__main__":
    mcp.run()
