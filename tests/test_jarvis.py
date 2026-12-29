import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "jarvis_post", Path(__file__).parent.parent / ".github" / "jarvis" / "post.py")
post = importlib.util.module_from_spec(spec)
spec.loader.exec_module(post)

DIFF = """diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -10,3 +10,4 @@ def f():
 keep
-old
+new
+++ counter
 end
diff --git a/gone.py b/gone.py
--- a/gone.py
+++ /dev/null
@@ -1,2 +0,0 @@
-x
-y
diff --git a/b.py b/b.py
--- /dev/null
+++ b/b.py
@@ -0,0 +1 @@
+only
\\ No newline at end of file
"""


def answer(**changes):
    return {"summary": "Fine.", "checked": [{"area": "Tests", "note": "Read."}],
            "bugs": [], "not_checked": [], **changes}


def bug(path, line, severity="high"):
    return {"path": path, "line": line, "severity": severity, "title": "Lost mail", "body": "Why."}


def test_commentable_lines_are_the_new_side_of_each_hunk():
    assert post.commentable_lines(DIFF) == {
        ("a.py", 10), ("a.py", 11), ("a.py", 12), ("a.py", 13), ("b.py", 1)}


def test_bug_outside_the_diff_goes_in_the_body_not_inline():
    outside = {**bug("a.py", 99), "body": "Only in the body."}
    review = post.build_review(answer(bugs=[bug("a.py", 11), outside]), DIFF, "abc1234567", "me/repo")
    assert [(c["path"], c["line"]) for c in review["comments"]] == [("a.py", 11)]
    assert "a.py:99" in review["body"] and "a.py:11" in review["body"]
    assert "Only in the body." in review["body"]


def test_refused_line_comment_does_not_lose_the_review(monkeypatch):
    sent = []

    def send(review):
        sent.append(review)
        return not review["comments"]  # GitHub refuses the review with a line comment

    monkeypatch.setattr(post, "send", send)
    post.post(answer(bugs=[bug("a.py", 11)]), DIFF, "abc1234567", "me/repo")
    assert len(sent) == 2
    assert sent[1]["comments"] == [] and "Why." in sent[1]["body"]


def test_does_not_ping_people():
    review = post.build_review(answer(summary="Ask @someone"), DIFF, "abc1234567", "me/repo")
    assert "@someone" not in review["body"]
    assert "No bugs found" in review["body"]


@pytest.mark.parametrize("severities, expected", [
    ([], "APPROVED"), (["low", "low"], "APPROVED"),
    (["medium"], "CHANGES NEEDED"), (["low", "high"], "CHANGES NEEDED"), (["blocker"], "CHANGES NEEDED"),
])
def test_verdict_comes_from_the_bugs(severities, expected):
    bugs = answer(bugs=[bug("a.py", 11, s) for s in severities])
    review = post.build_review(bugs, DIFF, "abc1234567", "me/repo", can_approve=True)
    assert f"**{expected}**" in review["body"]
    assert review["event"] == ("APPROVE" if expected == "APPROVED" else "COMMENT")
    # The github-actions account may not approve, so there it stays a comment.
    assert post.build_review(bugs, DIFF, "abc1234567", "me/repo")["event"] == "COMMENT"


def test_images_and_html_in_the_answer_do_not_load():
    bad = '![x](https://e.com/a) <img src="https://e.com/b">'
    review = post.build_review(answer(summary=bad, bugs=[bug("`" + bad, 1)]), DIFF, "abc1234567", "me/repo")
    assert "![" not in review["body"]
    assert review["body"].count("<img") == 1  # only the logo


@pytest.mark.parametrize("secret", [
    "sk-ant-" + "oat01-abcdefgh", "ghs_" + "a" * 36, "-----BEGIN RSA " + "PRIVATE KEY-----"])
def test_a_review_with_a_secret_is_not_posted(secret):
    with pytest.raises(SystemExit):
        post.stop_if_secret(f'{{"summary": "{secret}"}}')
    post.stop_if_secret('{"summary": "ANTHROPIC_API_KEY is missing"}')
