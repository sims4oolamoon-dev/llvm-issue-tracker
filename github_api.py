import requests
from datetime import datetime, timezone

API = "https://api.github.com"
REPO = "llvm/llvm-project"

class GitHub:
    def __init__(self, token=None):
        self.session = requests.Session()
        self.session.headers.update({
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "llvm-issue-scout"
        })
        if token:
            self.session.headers["Authorization"] = f"Bearer {token}"

    def request(self, method, path, **kwargs):
        url = path if path.startswith("http") else API + path
        r = self.session.request(method, url, timeout=30, **kwargs)
        if r.status_code == 403 and r.headers.get("X-RateLimit-Remaining") == "0":
            reset = r.headers.get("X-RateLimit-Reset", "unknown")
            raise RuntimeError(f"GitHub API rate limit exhausted; reset epoch {reset}")
        r.raise_for_status()
        if r.status_code == 204:
            return None
        return r.json()

    def search_issues(self, query, per_page=100, pages=1, sort="created", order="desc"):
        results = []
        for page in range(1, pages + 1):
            data = self.request("GET", "/search/issues", params={
                "q": query, "per_page": min(per_page, 100), "page": page,
                "sort": sort, "order": order
            })
            results.extend(data.get("items", []))
            if len(data.get("items", [])) < per_page:
                break
        return results

    def issue_details(self, number):
        return self.request("GET", f"/repos/{REPO}/issues/{number}")

    def comments(self, number, limit=50):
        return self.request("GET", f"/repos/{REPO}/issues/{number}/comments",
                            params={"per_page": min(limit, 100), "page": 1})

    def events(self, number, limit=100):
        return self.request("GET", f"/repos/{REPO}/issues/{number}/events",
                            params={"per_page": min(limit, 100), "page": 1})

    def associated_prs(self, number):
        # GitHub's timeline endpoint exposes cross-references more reliably than
        # title-text search, but it does not prove that a PR fixes the issue.
        try:
            timeline = self.request(
                "GET", f"/repos/{REPO}/issues/{number}/timeline",
                headers={"Accept": "application/vnd.github+json"},
                params={"per_page": 100}
            )
        except requests.HTTPError:
            return []
        prs = []
        for event in timeline:
            source = event.get("source", {}).get("issue", {})
            if source.get("pull_request"):
                prs.append(source)
        return prs

    def issue_bundle(self, item):
        number = item["number"]
        details = self.issue_details(number)
        comments = self.comments(number)
        events = self.events(number)
        prs = self.associated_prs(number)
        return {"issue": details, "comments": comments, "events": events, "prs": prs}
