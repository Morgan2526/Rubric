"""Regression tests for browser QA plans and owner-scoped edits."""
import json
import sqlite3
import unittest
from contextlib import closing
from workforce.browser_qa import repair_blocks, validate_cases


class BrowserQATest(unittest.TestCase):
    def test_model_edits_are_atomic_and_scoped_to_owned_files(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE artifacts(run_id TEXT,name TEXT,content TEXT)")
            db.execute("INSERT INTO artifacts VALUES('run','app.js','const label = 1;')")
            edits = [{"file":"app.js","old":"label","new":"count"}]
            self.assertEqual(repair_blocks(json.dumps({"edits":edits}),[],["app.js"],db,"run",[]),
                             [("app.js","const count = 1;","Source file")])
            edits.append({"file":"review.html","old":"failed","new":"passed"})
            self.assertEqual(repair_blocks(json.dumps({"edits":edits}),[],["app.js"],db,"run",[]),[])
            self.assertEqual(db.execute("SELECT content FROM artifacts").fetchone()[0],"const label = 1;")

    def test_empty_display_is_a_valid_expected_result(self):
        cases = [{"name":k,"actions":[{"action":"key","value":k}],"result":"output","expected":""}
                 for k in ("Delete","Backspace","Escape")]
        self.assertEqual(validate_cases({"cases":cases}),cases)
        cases[0]["actions"] = cases[1]["actions"]
        with self.assertRaises(ValueError):
            validate_cases({"cases":cases})

    def test_single_script_repair_preserves_page(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE artifacts(run_id TEXT,name TEXT,content TEXT)")
            db.execute("INSERT INTO artifacts VALUES('run','index.html','<button>Go</button><script>old()</script>')")
            response = chr(96)*3 + "javascript\nnewHandler()\n" + chr(96)*3
            fixed, = repair_blocks(response,[],["index.html"],db,"run",[])
            self.assertEqual(fixed[1],"<button>Go</button><script>\nnewHandler()\n</script>")
