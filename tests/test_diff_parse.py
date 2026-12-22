from __future__ import annotations

from leafgit.diff_parse import split_unified_diff

SAMPLE = """commit abc
 main.tex | 3 ++-

diff --git a/main.tex b/main.tex
index 1..2 100644
--- a/main.tex
+++ b/main.tex
@@ -1,2 +1,2 @@
 keep
-old
+new
diff --git a/new.tex b/new.tex
new file mode 100644
--- /dev/null
+++ b/new.tex
@@ -0,0 +1 @@
+hello
diff --git a/gone.tex b/gone.tex
deleted file mode 100644
--- a/gone.tex
+++ /dev/null
@@ -1 +0,0 @@
-bye
"""


def test_split_unified_diff() -> None:
    files = split_unified_diff(SAMPLE)
    assert [(f["path"], f["status"], f["added"], f["deleted"]) for f in files] == [
        ("main.tex", "M", 1, 1),
        ("new.tex", "A", 1, 0),
        ("gone.tex", "D", 0, 1),
    ]
    assert files[0]["patch"].startswith("diff --git a/main.tex")
    assert "commit abc" not in files[0]["patch"]


def test_split_unified_diff_empty() -> None:
    assert split_unified_diff("") == []
    assert split_unified_diff("no diff here\n") == []
