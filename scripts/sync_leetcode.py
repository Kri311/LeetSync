"""Sync the latest accepted LeetCode solutions. The workflow handles pushing."""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
STATE = Path("sync_state.json")
SOLUTIONS = Path("solutions")
BASE = "https://leetcode.com"
AUTH_ERROR = (
    "Refresh "
    "LEETCODE_SESSION and LEETCODE_CSRF_TOKEN in GitHub Secrets."
)
LANGUAGES = {
    "cpp": (".cpp", "//"),
    "java": (".java", "//"),
    "c": (".c", "//"),
    "python": (".py", "#"),
    "python3": (".py", "#"),
    "pandas": (".py", "#"),
    "csharp": (".cs", "//"),
    "javascript": (".js", "//"),
    "typescript": (".ts", "//"),
    "golang": (".go", "//"),
    "rust": (".rs", "//"),
    "kotlin": (".kt", "//"),
    "swift": (".swift", "//"),
    "scala": (".scala", "//"),
    "ruby": (".rb", "#"),
    "php": (".php", "//"),
    "dart": (".dart", "//"),
    "elixir": (".ex", "#"),
    "erlang": (".erl", "%"),
    "racket": (".rkt", ";;"),
    "bash": (".sh", "#"),
    "shell": (".sh", "#"),
    "mysql": (".sql", "--"),
    "mssql": (".sql", "--"),
    "oraclesql": (".sql", "--"),
    "postgresql": (".sql", "--"),
    "pythondata": (".py", "#"),
}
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
            raise SyncError(
                "Missing or malformed LEETCODE_SESSION or LEETCODE_CSRF_TOKEN. "
                "Set each GitHub secret to the cookie value only, without the name or semicolon."
            )
        self.session = session
        session.cookies.set("LEETCODE_SESSION", cookie, domain=".leetcode.com", secure=True)
        session.cookies.set("csrftoken", csrf, domain=".leetcode.com", secure=True)
        session.headers.update(
            {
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
                # Match the CSRF header to the cookie currently sent by Requests.
                prepared = self.session.prepare_request(requests.Request(method, BASE + path))
                cookies = dict(
                    item.strip().split("=", 1)
                    for item in prepared.headers.get("Cookie", "").split(";")
                    if "=" in item
                )
                if not cookies.get("csrftoken") or not cookies.get("LEETCODE_SESSION"):
                    raise SyncError(f"LeetCode cleared a required cookie before {path}. {AUTH_ERROR}")
                self.session.headers["x-csrftoken"] = cookies["csrftoken"]
                response = self.session.request(
                    method, BASE + path, timeout=(10, 30), allow_redirects=False, **kwargs
                )
            except requests.RequestException:
                reason = "network error"
            else:
                status = response.status_code
                if status in (401, 403) or 300 <= status < 400:
                    hint = " Access may also be restricted for this runner." if status == 403 else ""
                    raise SyncError(f"LeetCode {path} returned HTTP {status}.{hint} {AUTH_ERROR}")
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
                        body = None
                        reason = f"HTTP {status} with non-JSON or empty content"
                    else:
                        reason = f"HTTP {status} with an empty or unexpected JSON response"
                        if isinstance(body, dict) and body:
                            if body.get("is_signed_in") is False:
                                raise SyncError(f"LeetCode {path} reported signed out. {AUTH_ERROR}")
                            return body
            if attempt == 3:
                hint = f" {AUTH_ERROR}" if "content" in reason or "JSON" in reason else ""
                raise SyncError(f"LeetCode {path} failed after four attempts ({reason}).{hint}")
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
                raise SyncError(f"LeetCode denied GraphQL access to {field}. {AUTH_ERROR}")
            raise SyncError(
                f"LeetCode GraphQL error for {field}. Check the query and session. "
                "Refresh LEETCODE_SESSION and LEETCODE_CSRF_TOKEN in GitHub Secrets."
            )
        result = (body.get("data") or {}).get(field)
        if not isinstance(result, dict) or not result:
            raise SyncError(
                f"LeetCode GraphQL returned no {field} data. "
                "Check your session and refresh LEETCODE_SESSION and LEETCODE_CSRF_TOKEN "
                "in GitHub Secrets if needed."
            )
        return result

    def check_session(self):
        status = self.graphql(SESSION, "userStatus")
        if status.get("isSignedIn") is not True:
            raise SyncError(f"LeetCode userStatus did not confirm sign-in. {AUTH_ERROR}")

    def recent(self, limit):
        offset, lastkey = 0, None
        seen = set()
        while limit is None or offset < limit:
            size = 20 if limit is None else min(20, limit - offset)
            params = {"offset": offset, "limit": size}
            if lastkey:
                params["lastkey"] = lastkey
            page = self.request("GET", "/api/submissions/", params=params)
            rows = page.get("submissions_dump")
            if not isinstance(rows, list):
                self.check_session()
                raise SyncError("Signed in, but /api/submissions/ omitted submissions_dump.")
            if not rows:
                # An authenticated account can legitimately have no submissions.
                self.check_session()
                break
            ids = {str(row["id"]) for row in rows[:size]}
            if not ids - seen:
                raise SyncError(f"Repeated submissions page at offset {offset}. Import incomplete.")
            seen.update(ids)
            yield from rows[:size]
            offset += len(rows)
            lastkey = page.get("last_key") or page.get("lastKey") or page.get("lastkey")
            if not page.get("has_next", page.get("hasNext", True)):
                break


def pascal(title):
    words = re.findall(r"[A-Za-z0-9]+", title.replace("'", "").replace("’", ""))
    name = "".join(word[0].upper() + word[1:] for word in words)
    if not name:
        raise SyncError("Problem title has no usable filename characters.")
    return name


def filename(number, title, lang):
    return Path(lang) / f"#{number} - {pascal(title)}{LANGUAGES[lang][0]}"


def metric(details, key):
    display = details.get(key + "Display") or "N/A"
    percentile = details.get(key + "Percentile")
    beats = "N/A" if percentile is None else f"{float(percentile):.2f}%"
    return f"{display} (beats {beats})"


@dataclass
class Solution:
    number: str
    title: str
    slug: str
    difficulty: str
    language: str
    submission_id: int
    timestamp: int
    details: dict

    @property
    def order(self):
        return self.timestamp, self.submission_id

    @property
    def path(self):
        return filename(self.number, self.title, self.language)

    def record(self):
        return {
            "title": self.title,
            "slug": self.slug,
            "file_path": str(self.path),
            "submission_id": str(self.submission_id),
            "timestamp": self.timestamp,
        }

    def render(self, previous):
        date = datetime.fromtimestamp(self.timestamp, UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
        url = f"{BASE}/problems/{self.slug}/"
        runtime, memory = metric(self.details, "runtime"), metric(self.details, "memory")
        problem = f"#{self.number} - {self.title}"
        lines = [
            f"Problem: {problem}",
            f"Difficulty: {self.difficulty}",
            f"Language: {self.language}",
            f"Runtime: {runtime}",
            f"Memory: {memory}",
            f"Submission ID: {self.submission_id}",
            f"Submitted At: {date}",
            f"URL: {url}",
        ]
        if any(len(line.splitlines()) != 1 or "\n" in line or "\r" in line for line in lines):
            raise SyncError("Unexpected multiline submission metadata.")
        prefix = LANGUAGES[self.language][1]
        header = "\n".join(f"{prefix} {line}" for line in lines)
        code = self.details["code"]
        # Keep language directives before comments where the interpreter requires it.
        first = ""
        if code.startswith(("#!", "#lang ", "<?php\n", "<?php\r\n")):
            first, _, code = code.partition("\n")
            first += "\n"
        if self.language == "php" and not first:
            header = "<?php\n" + header + "\n?>"
        content = first + header + "\n\n" + code

        action = "refactor(leetcode): update" if previous else "feat(leetcode): add"
        ids = f"{previous['submission_id']} -> " if previous else ""
        message = (
            f"{action} {self.path.stem} ({self.language})\n\n"
            f"- Problem: {problem} ({self.difficulty})\n"
            f"- Language: {self.language}\n"
            f"- Runtime: {runtime} | Memory: {memory}\n"
            f"- Submission ID: {ids}{self.submission_id}\n"
            f"- Submitted At: {date}\n"
            f"- URL: [{url}]({url})\n"
        )
        return content, message


def collect(api, lang, limit, rows=None, questions=None):
    questions = {} if questions is None else questions
    latest = {}
    for row in api.recent(limit) if rows is None else rows:
        if row.get("statusDisplay", row.get("status_display")) != "Accepted" or row["lang"] != lang:
            continue
        slug = row.get("title_slug") or row["titleSlug"]
        sid = int(row["id"])
        if slug not in questions:
            questions[slug] = api.graphql(QUESTION, "question", titleSlug=slug)
        q = questions[slug]
        number = str(int(q["questionFrontendId"]))
        if not re.fullmatch(r"[a-z0-9-]+", q["titleSlug"]) or int(number) <= 0 or sid <= 0:
            raise SyncError("Invalid LeetCode problem or submission identifier.")
        details = api.graphql(DETAILS, "submissionDetails", submissionId=sid)
        if not isinstance(details.get("code"), str) or not details["code"].strip():
            raise SyncError(f"LeetCode returned no code for submission {sid}. {AUTH_ERROR}")
        solution = Solution(
            number,
            q["title"],
            q["titleSlug"],
            q["difficulty"],
            lang,
            sid,
            int(details["timestamp"]),
            details,
        )
        if number not in latest or solution.order > latest[number].order:
            latest[number] = solution
    return sorted(latest.values(), key=lambda solution: solution.order)


def git(*args):
    return subprocess.run(["git", *args], check=True, text=True, stdout=subprocess.PIPE).stdout


def legacy_moves(state, languages):
    moves = []
    for language in languages:
        for number, record in state.get(language, {}).items():
            if not number.isdecimal():
                raise SyncError(f"Invalid problem number in {STATE}.")
            target = filename(number, record["title"], language)
            source = Path(record["file_path"])
            if source == target:
                continue
            if source != SOLUTIONS / target.name or source.is_symlink() or not source.is_file():
                raise SyncError(f"Unexpected or missing legacy file for #{number} ({language}).")
            if target.exists() or target.is_symlink():
                raise SyncError(f"Refusing to overwrite {target} during migration.")
            moves.append((record, source, target))
    return moves


def commit_files(state, paths, message):
    STATE.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    git("add", "--", str(STATE), *paths)
    git("commit", "-m", message, "--", str(STATE), *paths)
    print(message.splitlines()[0])


def sync(api, lang, limit, dry_run):
    languages = [lang] if isinstance(lang, str) else lang
    if any(path.is_symlink() for path in [STATE, SOLUTIONS, *map(Path, languages)]):
        raise SyncError("Refusing to write through a symlink.")
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    moves = legacy_moves(state, languages)
    changes = []
    rows = list(api.recent(limit))
    print(f"Scanned {len(rows)} attempts (limit: {limit or 'all'}).")
    questions = {}
    solutions = sorted(
        (
            solution
            for language in languages
            for solution in collect(api, language, limit, rows, questions)
        ),
        key=lambda solution: solution.order,
    )
    print(f"Distinct qualifying problems: {len({s.number for s in solutions})}")
    for language in languages:
        count = sum(s.language == language for s in solutions)
        print(f"{language}: {count} distinct accepted problems in scan.")
    planned_paths = {}
    for solution in solutions:
        lang = solution.language
        records = state.setdefault(lang, {})
        old = records.get(solution.number)
        path = solution.path
        if old is not None:
            old_id = int(old["submission_id"])
            if solution.submission_id == old_id or solution.order <= (
                int(old["timestamp"]),
                old_id,
            ):
                continue
        prior = filename(solution.number, old["title"], lang) if old else None
        if any(
            entry["file_path"] == str(path)
            for key, group in state.items()
            if key != lang
            for entry in group.values()
        ):
            raise SyncError(f"Another language already owns {path}. Use a separate branch.")
        if path.is_symlink() or (path != prior and path.exists()) or (prior and prior.is_symlink()):
            raise SyncError(f"Refusing to overwrite an unmanaged file or symlink for {path}.")
        if path in planned_paths and planned_paths[path] != lang:
            raise SyncError(f"Multiple languages would write {path}. Use separate branches.")
        planned_paths[path] = lang
        content, message = solution.render(old)
        changes.append((solution, prior, content, message))

    if not changes and not moves:
        print(f"No new or updated accepted submissions for {', '.join(languages)}.")
        return
    if dry_run:
        for _, source, target in moves:
            print(f"[dry-run] Move {source} to {target}")
        for solution, _, _, message in changes:
            print(f"[dry-run] {solution.path}\n{message}")
        return
    if Path.cwd() == ROOT or Path(git("rev-parse", "--show-toplevel").strip()) != Path.cwd():
        raise SyncError("Choose the root of a separate solutions checkout with --destination.")
    if git("diff", "--cached", "--name-only") or git(
        "status", "--porcelain", "--", str(STATE), str(SOLUTIONS), *languages
    ):
        raise SyncError(
            "Commit or stash staged changes and local edits to solutions or state first."
        )
    if moves:
        moved = []
        for record, source, target in moves:
            target.parent.mkdir(exist_ok=True)
            source.rename(target)
            record["file_path"] = str(target)
            moved.extend([str(source), str(target)])
        commit_files(state, moved, "refactor(leetcode): organize existing solutions by language")
    for solution, prior, content, message in changes:
        solution.path.parent.mkdir(exist_ok=True)
        paths = [str(solution.path)]
        solution.path.write_text(content, encoding="utf-8", newline="")
        if prior and prior != solution.path and prior.exists():
            prior.unlink()
            paths.append(str(prior))
        state[solution.language][solution.number] = solution.record()
        commit_files(state, paths, message)



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run", action="store_true", help="Preview commits without writing files"
    )
    parser.add_argument("--destination", type=Path, help="Root of the separate solutions checkout")
    args = parser.parse_args()
    if args.destination is None and not args.dry_run:
        parser.error("--destination is required for commits to the solutions repository")
    destination = (args.destination or ROOT).resolve()
    if args.destination is not None and (
        destination == ROOT or not (destination / ".git").exists()
    ):
        raise SyncError("Choose the root of a separate solutions checkout with --destination.")
    os.chdir(destination)
    languages = list(
        dict.fromkeys(
            part.strip() for part in os.getenv("TARGET_LANGUAGE", "java,python3,scala").split(",")
        )
    )
    limit = os.getenv("LOOKBACK_LIMIT", "all").strip()
    if any(lang not in LANGUAGES for lang in languages):
        raise SyncError("Unknown TARGET_LANGUAGE entry. Choose from " + ", ".join(sorted(LANGUAGES)))
    if limit.lower() == "all":
        limit = None
    elif limit.isdecimal() and int(limit) > 0:
        limit = int(limit)
    else:
        raise SyncError("LOOKBACK_LIMIT must be 'all' or a positive integer.")
    with requests.Session() as session:
        api = LeetCode(
            session,
            os.getenv("LEETCODE_SESSION", "").strip(),
            os.getenv("LEETCODE_CSRF_TOKEN", "").strip(),
        )
        api.check_session()
        sync(api, languages, limit, args.dry_run)


if __name__ == "__main__":
    try:
        main()
    except SyncError as exc:
        sys.exit(f"Sync failed: {exc}")
    except subprocess.CalledProcessError:
        sys.exit("Git failed. Check repository status, author configuration and permissions.")
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError, OSError) as exc:
        sys.exit(
            f"Sync failed ({type(exc).__name__}). Check API fields, sync_state.json and file access."
        )
