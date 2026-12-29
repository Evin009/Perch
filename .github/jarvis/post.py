"""Turns Jarvis's answer into one GitHub review with comments on the lines.

With no bug above low, Jarvis approves the PR. Otherwise it comments. It never blocks a merge.
`--dry-run` prints the review instead of posting it.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

APPROVE, CHANGES = "✅ **APPROVED**", "🛠️ **CHANGES NEEDED**"
SEVERITY = {"blocker": "🔴 Blocker", "high": "🟠 High", "medium": "🟡 Medium", "low": "⚪ Low"}
RERUN = "Add the `jarvis` label for another review."
LOGO = "https://raw.githubusercontent.com/{repo}/{sha}/.github/jarvis/logo.png"


SECRET = re.compile(r"sk-ant-[\w-]{8}|gh[opsur]_\w{16}|github_pat_\w{16}|ya29\.[\w-]{16}|GOCSPX-[\w-]{8}"
                    r"|BEGIN [A-Z ]*PRIVATE KEY")


def commentable_lines(diff: str) -> set[tuple[str, int]]:
    """(path, line) pairs in the new files that GitHub accepts a comment on."""
    lines, path, new, left_old, left_new = set(), None, 0, 0, 0
    for row in diff.splitlines():
        if left_old > 0 or left_new > 0:  # inside a hunk
            if row.startswith("\\"):
                continue
            if not row.startswith("-"):
                lines.add((path, new))
                new += 1
                left_new -= 1
            if not row.startswith("+"):
                left_old -= 1
        elif row.startswith("+++ "):
            path = row[4:].removeprefix("b/").rstrip("\t")
        elif m := re.match(r"@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", row):
            left_old, new, left_new = int(m[1] or 1), int(m[2]), int(m[3] or 1)
    return lines


def quiet(text: str) -> str:
    """Stop @names from notifying people, and images from loading other sites."""
    text = text.replace("![", "!\u200b[").replace("<", "&lt;")
    return re.sub(r"@(?=\w)", "@\u200b", text)


def place(bug: dict) -> str:
    return f"`{quiet(bug['path']).replace('`', '')}:{bug['line']}`"


def stop_if_secret(text: str) -> None:
    """The review is public. Post nothing at all if it holds something like a login."""
    if SECRET.search(text):
        sys.exit("The review looks like it holds a secret, so it was not posted.")


def verdict(bugs: list[dict]) -> str:
    """Set by the bugs, not by the model. Only low bugs may stay open."""
    return APPROVE if all(b["severity"] == "low" for b in bugs) else CHANGES


def build_review(answer: dict, diff: str, sha: str, repo: str, can_approve: bool = False) -> dict:
    """An empty diff puts every bug in the body."""
    allowed = commentable_lines(diff)
    bugs = answer["bugs"]
    inline = [b for b in bugs if (b["path"], b["line"]) in allowed]
    other = [b for b in bugs if b not in inline]

    logo = f'<img src="{LOGO.format(repo=repo, sha=sha)}" width="64" align="left" alt="Jarvis logo">'
    out = [f"{logo}\n\n# {verdict(bugs)}", quiet(answer["summary"]) + '\n<br clear="left">']
    if bugs:
        out.append("**Bugs**\n" + "\n".join(
            f"- {SEVERITY[b['severity']]}: {quiet(b['title'])} ({place(b)})" for b in bugs))
    else:
        out.append("**No bugs found.**")
    for b in other:  # not on a changed line, so it cannot be an inline comment
        out.append(f"**{quiet(b['title'])}** ({place(b)})\n\n{quiet(b['body'])}")
    out.append("**What I checked**\n" + "\n".join(
        f"- **{quiet(c['area'])}:** {quiet(c['note'])}" for c in answer["checked"]))
    if answer["not_checked"]:
        out.append("**Not checked**\n" + "\n".join(f"- {quiet(n)}" for n in answer["not_checked"]))
    out.append(f"<sub>Reviewed {sha[:7]}. {RERUN}</sub>")
    return {
        "commit_id": sha,
        "event": "APPROVE" if can_approve and verdict(bugs) == APPROVE else "COMMENT",
        "body": "\n\n".join(out),
        "comments": [{"path": b["path"], "line": b["line"], "side": "RIGHT",
                      "body": f"**{SEVERITY[b['severity']]}: {quiet(b['title'])}**\n\n{quiet(b['body'])}"}
                     for b in inline],
    }


def send(review: dict) -> bool:
    """False if GitHub refused the review as invalid (422). Other errors stop the job."""
    result = subprocess.run(
        ["gh", "api", f"repos/{os.environ['GH_REPO']}/pulls/{os.environ['PR']}/reviews", "--input", "-"],
        input=json.dumps(review), text=True, capture_output=True)
    if result.returncode == 0:
        return True
    print(result.stderr, file=sys.stderr)
    if "HTTP 422" in result.stderr:
        return False
    sys.exit("Could not post the review.")


def post(answer: dict, diff: str, sha: str, repo: str, can_approve: bool = False) -> dict:
    """One refused line comment makes GitHub drop the whole review, so then post it without any."""
    review = build_review(answer, diff, sha, repo, can_approve)
    if not send(review):
        review = build_review(answer, "", sha, repo, can_approve)
        if not send(review):
            sys.exit("GitHub refused the review twice.")
    return review


def main() -> None:
    if not os.environ.get("REVIEW"):
        sys.exit("Jarvis gave no answer. See the Review step above.")
    stop_if_secret(os.environ["REVIEW"])
    args = (json.loads(os.environ["REVIEW"]), Path(".jarvis/diff.patch").read_text(errors="replace"),
            os.environ["HEAD_SHA"], os.environ["GH_REPO"], os.environ.get("CAN_APPROVE") == "true")
    if "--dry-run" in sys.argv:
        print(json.dumps(build_review(*args), indent=2, ensure_ascii=False))
        return
    review = post(*args)
    print(f"Posted: {review['body'].splitlines()[2]}, {len(review['comments'])} line comments")


if __name__ == "__main__":
    main()
