import base64

import httpx
from runbooks import policy_name_to_slug

GITHUB_API = "https://api.github.com"
REPO = "greenearth-social/internal-tools"


def _headers(token: str) -> dict:
    return {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github+json",
    }


def create_runbook_pr(token: str, policy_name: str, title: str, content: str) -> dict:
    """Open a runbook PR against the internal-tools repo.

    Returns a dict with the PR's html_url, node_id, and number so callers
    can chain reviewer requests off the same PR.
    """
    # Known bug, internal-tools#133: if a step after creating the branch fails, the
    # branch stays, and every retry for this policy fails because it already exists.
    slug = policy_name_to_slug(policy_name)
    branch = f"runbook/{slug}"
    file_path = f"oncall/runbooks/{slug}.md"
    file_content = f"---\nalert_id: {slug}\n---\n\n# {title}\n\n{content}\n"
    encoded = base64.b64encode(file_content.encode()).decode()

    with httpx.Client(headers=_headers(token), base_url=GITHUB_API) as client:
        ref_resp = client.get(f"/repos/{REPO}/git/refs/heads/main")
        ref_resp.raise_for_status()
        sha = ref_resp.json()["object"]["sha"]

        branch_resp = client.post(
            f"/repos/{REPO}/git/refs",
            json={"ref": f"refs/heads/{branch}", "sha": sha},
        )
        branch_resp.raise_for_status()

        file_resp = client.put(
            f"/repos/{REPO}/contents/{file_path}",
            json={
                "message": f"docs(oncall): add runbook for {slug}",
                "content": encoded,
                "branch": branch,
            },
        )
        file_resp.raise_for_status()

        pr_resp = client.post(
            f"/repos/{REPO}/pulls",
            json={
                "title": f"runbook: add {slug}",
                "head": branch,
                "base": "main",
                "body": f"Adds runbook for `{slug}` captured after incident.",
            },
        )
        pr_resp.raise_for_status()
        pr_json = pr_resp.json()
        return {
            "html_url": pr_json["html_url"],
            "node_id": pr_json["node_id"],
            "number": pr_json["number"],
        }


def request_pr_reviewers(token: str, pr_number: int, reviewers: list[str]) -> None:
    """Request reviews from the given GitHub handles on a PR in the internal-tools repo."""
    if not reviewers:
        return
    resp = httpx.post(
        f"{GITHUB_API}/repos/{REPO}/pulls/{pr_number}/requested_reviewers",
        headers=_headers(token),
        json={"reviewers": reviewers},
    )
    resp.raise_for_status()
