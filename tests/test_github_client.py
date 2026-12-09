import httpx
import pytest

from app.github.client import (
    GitHubAuthError, GitHubError, GitHubNotFound, GitHubRateLimited, HttpGitHubClient,
)
from app.github.url import PRRef

REF = PRRef("acme", "shop", 7)


def client(handler, token="secret-token"):
    return HttpGitHubClient(token, transport=httpx.MockTransport(handler))


def test_get_pr_sends_auth_and_fixed_host():
    seen = {}

    def handler(request):
        seen["url"], seen["auth"] = str(request.url), request.headers.get("authorization")
        return httpx.Response(200, json={"title": "t"})

    assert client(handler).get_pr(REF) == {"title": "t"}
    assert seen == {"url": "https://api.github.com/repos/acme/shop/pulls/7", "auth": "Bearer secret-token"}


def test_no_auth_header_without_token():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={})

    client(handler, token="").get_pr(REF)
    assert seen["auth"] is None


def test_list_files_paginates():
    pages = {1: [{"filename": f"f{i}.py"} for i in range(100)], 2: [{"filename": "last.py"}]}

    def handler(request):
        return httpx.Response(200, json=pages[int(request.url.params["page"])])

    files = client(handler).list_pr_files(REF)
    assert len(files) == 101 and files[-1]["filename"] == "last.py"


def test_list_files_returns_only_files_of_the_tree():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"tree": [{"path": "app", "type": "tree"},
                                                  {"path": "app/pay.py", "type": "blob"}]})

    assert client(handler).list_files(REF, "abc123") == ["app/pay.py"]
    assert seen["url"] == "https://api.github.com/repos/acme/shop/git/trees/abc123?recursive=1"


@pytest.mark.parametrize("response,exc", [
    (httpx.Response(401, json={}), GitHubAuthError),
    (httpx.Response(403, json={}), GitHubAuthError),
    (httpx.Response(403, headers={"x-ratelimit-remaining": "0"}, json={}), GitHubRateLimited),
    (httpx.Response(429, json={}), GitHubRateLimited),
    (httpx.Response(404, json={}), GitHubNotFound),
    (httpx.Response(500, json={}), GitHubError),
])
def test_error_mapping_never_leaks_token(response, exc):
    with pytest.raises(exc) as info:
        client(lambda r: response).get_pr(REF)
    assert "secret-token" not in str(info.value)


def test_network_failure_is_wrapped():
    def handler(request):
        raise httpx.ConnectTimeout("boom", request=request)

    with pytest.raises(GitHubError, match="ConnectTimeout"):
        client(handler).get_pr(REF)


def test_file_content_and_review_payload():
    calls = []

    def handler(request):
        calls.append(request)
        if request.method == "POST":
            return httpx.Response(200, json={"html_url": "u"})
        return httpx.Response(200, text="print(1)\n")

    c = client(handler)
    assert c.get_file_content(REF, "app/my file.py", "abc") == "print(1)\n"
    assert "app/my%20file.py" in str(calls[0].url) and calls[0].url.params["ref"] == "abc"
    c.create_review(REF, head_sha="abc", body="b", comments=[{"path": "p", "line": 1, "side": "RIGHT", "body": "x"}])
    import json
    payload = json.loads(calls[1].content)
    assert payload["event"] == "COMMENT" and payload["commit_id"] == "abc"
