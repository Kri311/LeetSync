"""Sync the latest accepted LeetCode solutions. The workflow handles pushing."""

import re
import sys
import time

import requests

BASE = "https://leetcode.com"
AUTH_ERROR = (
    "LeetCode authentication failed or returned an empty response. Refresh "
    "LEETCODE_SESSION and LEETCODE_CSRF_TOKEN in GitHub Secrets."
)
DETAILS = """
query submissionDetails($submissionId: Int!) {
  submissionDetails(submissionId: $submissionId) {
    code runtimeDisplay runtimePercentile memoryDisplay memoryPercentile timestamp
  }
}"""
QUESTION = """
query questionData($titleSlug: String!) {
  question(titleSlug: $titleSlug) { questionFrontendId title titleSlug difficulty }
}"""
SESSION = "query globalData { userStatus { isSignedIn } }"


class SyncError(Exception):
    pass


class LeetCode:
    def __init__(self, session, cookie, csrf):
        if not cookie or not csrf or re.search(r"[\s;]", cookie + csrf):
            raise SyncError(AUTH_ERROR)
        self.session = session
        session.headers.update(
            {
                "Cookie": f"LEETCODE_SESSION={cookie}; csrftoken={csrf}",
                "x-csrftoken": csrf,
                "Referer": BASE + "/",
                "Origin": BASE,
                "Accept": "application/json, text/plain, */*",
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            }
        )
        self.delay = 0

    def request(self, method, path, **kwargs):
        for attempt in range(4):
            if self.delay:
                time.sleep(self.delay)
            self.delay = 1.5
            try:
                response = self.session.request(
                    method, BASE + path, timeout=(10, 30), allow_redirects=False, **kwargs
                )
            except requests.RequestException:
                reason = "network error"
            else:
                status = response.status_code
                if status in (401, 403) or 300 <= status < 400:
                    raise SyncError(AUTH_ERROR)
                if status == 429 or status >= 500:
                    reason = f"HTTP {status}"
                    retry = response.headers.get("Retry-After", "")
                    if retry.isdigit():
                        self.delay = max(self.delay, int(retry))
                elif status >= 400:
                    raise SyncError(
                        f"LeetCode {path} returned HTTP {status}. Check the API schema."
                    )
                else:
                    try:
                        body = response.json()
                    except ValueError:
                        raise SyncError(AUTH_ERROR) from None
                    if not isinstance(body, dict) or not body or body.get("is_signed_in") is False:
                        raise SyncError(AUTH_ERROR)
                    return body
            if attempt == 3:
                raise SyncError(f"LeetCode {path} failed after four attempts ({reason}).")
            self.delay = max(self.delay, 2 ** (attempt + 1))
            print(f"LeetCode {reason}, retrying in {self.delay}s.", file=sys.stderr)

    def graphql(self, query, field, **variables):
        body = self.request("POST", "/graphql", json={"query": query, "variables": variables})
        if body.get("errors"):
            errors = str(body["errors"]).lower()
            if any(
                word in errors
                for word in ("auth", "login", "log in", "permission", "signed in", "csrf")
            ):
                raise SyncError(AUTH_ERROR)
            raise SyncError(
                f"LeetCode GraphQL error for {field}. Check the query and session. "
                "Refresh LEETCODE_SESSION and LEETCODE_CSRF_TOKEN in GitHub Secrets."
            )
        result = (body.get("data") or {}).get(field)
        if not isinstance(result, dict) or not result:
            raise SyncError(AUTH_ERROR)
        return result

    def recent(self, limit):
        offset, lastkey = 0, None
        while offset < limit:
            size = min(20, limit - offset)
            params = {"offset": offset, "limit": size}
            if lastkey:
                params["lastkey"] = lastkey
            page = self.request("GET", "/api/submissions/", params=params)
            rows = page.get("submissions_dump")
            if not isinstance(rows, list):
                raise SyncError(AUTH_ERROR)
            if not rows:
                # An authenticated account can legitimately have no submissions.
                if self.graphql(SESSION, "userStatus").get("isSignedIn") is not True:
                    raise SyncError(AUTH_ERROR)
                break
            yield from rows[:size]
            offset += len(rows)
            lastkey = page.get("last_key") or page.get("lastKey")
            if not page.get("has_next", page.get("hasNext", len(rows) == size)):
                break
