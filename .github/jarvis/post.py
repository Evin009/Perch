"""Turns Jarvis's answer into one GitHub review with comments on the lines.

Always posts a plain comment review. Jarvis never approves or blocks a PR.
`--dry-run` prints the review instead of posting it.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

VERDICT = {"merge": "🟢 Merge", "merge_after_fixes": "🟡 Merge after fixes",
           "do_not_merge": "🔴 Do not merge"}
SEVERITY = {"blocker": "🔴 Blocker", "high": "🟠 High", "medium": "🟡 Medium", "low": "⚪ Low"}
RERUN = "Add the `jarvis` label for another review."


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
    """Stop @names from notifying people."""
    return re.sub(r"@(?=\w)", "@\u200b", text)


def build_review(answer: dict, diff: str, sha: str) -> dict:
    allowed = commentable_lines(diff)
    bugs = answer["bugs"]
    inline = [b for b in bugs if (b["path"], b["line"]) in allowed]
    other = [b for b in bugs if b not in inline]

    out = [f"## Jarvis: {VERDICT[answer['verdict']]}", quiet(answer["summary"])]
    if bugs:
        out.append("**Bugs**\n" + "\n".join(
            f"- {SEVERITY[b['severity']]}: {quiet(b['title'])} (`{b['path']}:{b['line']}`)" for b in bugs))
    else:
        out.append("**No bugs found.**")
    for b in other:  # not on a changed line, so it cannot be an inline comment
        out.append(f"**{quiet(b['title'])}** (`{b['path']}:{b['line']}`)\n\n{quiet(b['body'])}")
    out.append("**What I checked**\n" + "\n".join(
        f"- **{quiet(c['area'])}:** {quiet(c['note'])}" for c in answer["checked"]))
    if answer["not_checked"]:
        out.append("**Not checked**\n" + "\n".join(f"- {quiet(n)}" for n in answer["not_checked"]))
    out.append(f"<sub>Reviewed {sha[:7]}. {RERUN}</sub>")
    return {
        "commit_id": sha,
        "event": "COMMENT",
        "body": "\n\n".join(out),
        "comments": [{"path": b["path"], "line": b["line"], "side": "RIGHT",
                      "body": f"**{SEVERITY[b['severity']]}: {quiet(b['title'])}**\n\n{quiet(b['body'])}"}
                     for b in inline],
    }


def main() -> None:
    if not os.environ.get("REVIEW"):
        sys.exit("Jarvis gave no answer. See the Review step above.")
    review = build_review(json.loads(os.environ["REVIEW"]),
                          Path(".jarvis/diff.patch").read_text(errors="replace"), os.environ["HEAD_SHA"])
    if "--dry-run" in sys.argv:
        print(json.dumps(review, indent=2, ensure_ascii=False))
        return
    subprocess.run(
        ["gh", "api", f"repos/{os.environ['GH_REPO']}/pulls/{os.environ['PR']}/reviews", "--input", "-"],
        input=json.dumps(review), text=True, check=True, stdout=subprocess.DEVNULL)
    print(f"Posted: {review['body'].splitlines()[0]}, {len(review['comments'])} line comments")


if __name__ == "__main__":
    main()
