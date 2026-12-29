import importlib.util
from pathlib import Path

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
    return {"verdict": "merge", "summary": "Fine.", "checked": [{"area": "Tests", "note": "Read."}],
            "bugs": [], "not_checked": [], **changes}


def bug(path, line):
    return {"path": path, "line": line, "severity": "high", "title": "Lost mail", "body": "Why."}


def test_commentable_lines_are_the_new_side_of_each_hunk():
    assert post.commentable_lines(DIFF) == {
        ("a.py", 10), ("a.py", 11), ("a.py", 12), ("a.py", 13), ("b.py", 1)}


def test_bug_outside_the_diff_goes_in_the_body_not_inline():
    review = post.build_review(answer(bugs=[bug("a.py", 11), bug("a.py", 99)]), DIFF, "abc1234567")
    assert [(c["path"], c["line"]) for c in review["comments"]] == [("a.py", 11)]
    assert "a.py:99" in review["body"] and "a.py:11" in review["body"]


def test_never_approves_and_never_pings_people():
    review = post.build_review(answer(summary="Ask @someone"), DIFF, "abc1234567")
    assert review["event"] == "COMMENT"
    assert "@someone" not in review["body"]
    assert "No bugs found" in review["body"]
