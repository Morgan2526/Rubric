"""Exercise public HTTP routes against a small loopback Ollama protocol fixture."""
import io
import json
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, Request
from zipfile import ZipFile

from app import Handler
from verify_mission import verify
from workforce.engine import Engine, artifacts_from
from workforce.ollama import Ollama
from workforce.store import Store
from workforce.artifacts import inspect_files, sibling_import_repairs
from workforce.sources import read_url, VisibleText


class QuietHandler(Handler):
    def log_message(self, *args):
        pass


class FakeOllama(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def output(self, data):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def do_GET(self):
        if self.path == "/api/tags":
            if self.server.offline:
                self.send_error(503)
                return
            self.output({"models": [{"name": name, "size": 100, "capabilities": ["completion"]}
                                    for name in self.server.models]})
        else:
            self.send_error(404)

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/show":
            info = {"model_info": {"general.architecture": "fixture"}}
            if self.server.remote:
                info["remote_host"] = "https://example.invalid"
            self.output(info)
        elif self.path == "/api/chat":
            prompt = data["messages"][-1]["content"]
            self.server.prompts.append(prompt)
            override = getattr(self.server, "reply", None)
            if override:
                value = override(data)
                if value is not None:
                    try:
                        self.output(value if isinstance(value,dict) else {"message":{"content":value}})
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                        pass
                    return
            if "format" in data:
                agents = data["format"]["properties"]["assignments"]["items"]["properties"]["agent"]["enum"]
                answer = json.dumps({"assignments": [{"agent": a, "task": "Complete your role"} for a in agents]})
            elif "Your assignment" in prompt and data["messages"][0]["content"].startswith("Software engineer"):
                fence = chr(96) * 3
                answer = ("#### sum_two.py\n" + fence + "python\ndef add(x, y):\n    return x + y\n" + fence
                          + "\n#### test_sum_two.py\n" + fence + "python\nimport unittest\nfrom sum_two import add\n"
                          + "class TestAdd(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(1, 2), 3)\n" + fence)
            elif "Your assignment" in prompt:
                answer = "Local research evidence"
            else:
                answer = "The requested files are ready."
            self.output({"message": {"content": answer}, "eval_count": 9})
        elif self.path == "/api/pull":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"status":"pulling layer","completed":5,"total":10}\n')
            self.wfile.flush()
            self.server.pull_gate.wait(3)
            if data["model"] == "bad:latest":
                self.wfile.write(b'{"error":"missing manifest"}\n')
            else:
                self.server.models.add(data["model"])
                self.wfile.write(b'{"status":"success"}\n')
        else:
            self.send_error(404)


class WorkforceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "workforce.sqlite3"
        self.runtime = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
        self.runtime.models = {"tiny:latest"}
        self.runtime.offline = self.runtime.remote = False
        self.runtime.prompts = []
        self.runtime.pull_gate = threading.Event()
        self.start_server(self.runtime)
        self.db = Store(self.path, "tiny:latest")
        self.engine = Engine(self.db, Ollama(self.runtime.server_port))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        self.server.engine = self.engine
        self.start_server(self.server)
        self.worker = threading.Thread(target=self.engine.worker, daemon=True)
        self.worker.start()
        self.addCleanup(self.stop_worker)
        self.client = build_opener(ProxyHandler({}))
        self.base = "http://127.0.0.1:" + str(self.server.server_port)

    def start_server(self, server):
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def stop_worker(self):
        self.engine.stopping.set()
        self.engine.wake.set()
        self.worker.join(3)
        self.runtime.pull_gate.set()

    def request(self, path, method="GET", data=None, headers=None):
        payload = json.dumps(data or {}).encode() if method != "GET" else None
        req = Request(self.base + path, payload, {"Content-Type": "application/json", **(headers or {})}, method=method)
        with self.client.open(req, timeout=4) as response:
            if response.headers.get_content_type() == "application/json":
                return json.load(response)
            return response.read()

    def wait_for(self, callback):
        end = time.monotonic() + 6
        while time.monotonic() < end:
            value = callback()
            if value:
                return value
            time.sleep(.02)
        self.fail("Timed out waiting for a local job.")

    def test_team_handoffs_zip_and_real_python_verification(self):
        key = self.request("/api/missions", "POST", {"brief": "Implement and test addition."})["id"]
        path = "/api/missions/" + key
        self.wait_for(lambda: self.db.run(key)["status"] not in ("queued", "running"))
        result = self.request(path)
        self.assertEqual(result["status"], "completed", result["error"])
        self.assertEqual([s["agent"] for s in result["steps"]], ["Atlas", "Scout", "Forge", "Sage", "Atlas"])
        self.assertIn("Local research evidence", self.runtime.prompts[2])
        self.assertIn("Python syntax passed", self.runtime.prompts[3])
        with ZipFile(io.BytesIO(self.request(path + "/files.zip"))) as archive:
            self.assertEqual(set(archive.namelist()), {"sum_two.py", "test_sum_two.py"})
        self.assertEqual(verify(self.path, key, "sum_two.py", 5), 0)
        self.assertEqual([r["status"] for r in self.request(path)["checks"]], ["passed", "passed"])

    def test_agents_and_historical_snapshot(self):
        data = dict(name="Nova", role="Writer", instructions="Write clearly.", model="tiny")
        key = self.request("/api/agents", "POST", data)["id"]
        with self.assertRaises(HTTPError) as err:
            self.request("/api/agents", "POST", data)
        self.assertEqual(err.exception.code, 409)
        run = self.request("/api/missions", "POST", {"brief": "Write a greeting.", "agent": key})["id"]
        self.request("/api/agents/" + key, "PUT", {**data, "name": "Echo"})
        self.request("/api/agents/" + key, "DELETE")
        self.wait_for(lambda: self.db.run(run)["status"] == "completed")
        result = self.request("/api/missions/" + run)
        self.assertEqual([a["name"] for a in result["crew"]], ["Atlas", "Nova"])
        self.assertEqual(result["steps"][1]["agent"], "Nova")

    def test_pull_progress_dedup_success_and_failure(self):
        url = "/api/pulls"
        first = self.request(url, "POST", {"model": "new"})
        def progress():
            return self.request("/api/workspace")["pulls"][0]
        self.wait_for(lambda: progress()["status"] == "running")
        self.assertEqual(progress()["completed"], 5)
        self.assertEqual(first, self.request(url, "POST", {"model": "new:latest"}))
        self.runtime.pull_gate.set()
        self.wait_for(lambda: progress()["status"] == "completed")
        self.assertIn("new:latest", self.engine.available())
        self.request(url, "POST", {"model": "bad"})
        self.wait_for(lambda: progress()["status"] == "failed")
        self.assertIn("missing manifest", progress()["detail"])

    def test_offline_runtime_keeps_saved_workspace_visible(self):
        self.runtime.offline = True
        data = self.request("/api/workspace")
        self.assertFalse(data["runtime"]["online"])
        self.assertEqual(len(data["agents"]), 4)
        key = self.request("/api/missions", "POST", {"brief": "Hello"})["id"]
        self.wait_for(lambda: self.db.run(key)["status"] == "waiting")
        self.runtime.offline = False
        self.wait_for(lambda: self.db.run(key)["status"] == "completed")

    def test_remote_metadata_blocks_prompt_and_cross_origin_blocks_write(self):
        self.runtime.remote = True
        run = self.request("/api/missions", "POST", {"brief": "Hello"})["id"]
        self.wait_for(lambda: self.db.run(run)["status"] == "failed")
        self.assertFalse(self.runtime.prompts)
        with self.assertRaises(HTTPError) as err:
            self.request("/api/pulls", "POST", {"model":"tiny"}, {"Origin":"https://example.invalid"})
        self.assertEqual(err.exception.code, 403)

    def test_recovery_and_cancel(self):
        self.stop_worker()
        a = self.engine.submit({"brief":"One"})["id"]
        b = self.engine.submit({"brief":"Two"})["id"]
        c = self.engine.submit({"brief":"Three"})["id"]
        with self.db.db() as db:
            db.execute("UPDATE runs SET status='running' WHERE id=?", (b,))
        self.engine.cancel(c)
        recovered = Store(self.path, "tiny:latest")
        self.assertEqual([recovered.run(key)["status"] for key in (a,b,c)], ["queued","queued","cancelled"])

    def test_artifact_path_and_syntax_checks(self):
        fence = chr(96)*3
        def file(name):
            return "#### " + name + "\n" + fence + "python\nif\n" + fence + "\n"
        got = list(artifacts_from(file("../outside.py") + file("CON.py") + file("src/bad.py")))
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][0], "src/bad.py")
        self.assertIn("syntax failed", got[0][2])

    def test_pinned_mission_follows_nested_chain_and_keeps_it_after_reassignment(self):
        data = dict(name="Nova", role="Technical writer", instructions="Write clearly.", model="tiny")
        nova = self.request("/api/agents", "POST", {**data, "reports_to": "forge"})["id"]
        leaf = self.request("/api/agents", "POST", {**data, "name": "Lux", "reports_to": nova})["id"]
        run = self.request("/api/missions", "POST", {"brief": "Write a short guide.", "agent": leaf})["id"]
        self.request("/api/agents/" + nova, "PUT", {**data, "reports_to": "scout"})
        self.wait_for(lambda: self.db.run(run)["status"] not in ("running","queued"))
        saved = self.request("/api/missions/" + run)
        self.assertEqual(saved["status"], "completed", saved["error"])
        self.assertEqual(saved["target"], leaf)
        self.assertEqual([(s["agent"], s["stage"]) for s in saved["steps"]], [
            ("Atlas","Delegation"), ("Forge","Delegation"), ("Nova","Delegation"), ("Lux","Assignment"),
            ("Nova","Team report"), ("Forge","Team report"), ("Atlas","Final review")])
        self.assertEqual(next(a["reports_to"] for a in saved["crew"] if a["id"] == nova), "forge")
        self.assertIn("Return your deliverable to Nova", self.runtime.prompts[3])
        self.assertIn("Your direct reports' outputs:\nLux", self.runtime.prompts[4])

    def test_reporting_validation_and_promoting_children_on_removal(self):
        roster = {agent["id"]: agent for agent in self.db.agents()}
        forge = roster["forge"]
        self.request("/api/agents/forge", "PUT", {**forge, "reports_to": "scout"})
        for child, parent in [("atlas","forge"), ("scout","forge"), ("forge","forge"), ("forge","missing"), ("forge",None)]:
            with self.subTest(child=child, parent=parent), self.assertRaises(HTTPError) as err:
                self.request("/api/agents/" + child, "PUT", {**roster[child], "reports_to": parent})
            self.assertEqual(err.exception.code, 400)
        legacy_update = {key: value for key, value in forge.items() if key != "reports_to"}
        self.runtime.offline = True
        self.request("/api/agents/forge", "PUT", legacy_update)
        self.assertEqual(next(a["reports_to"] for a in self.db.agents() if a["id"]=="forge"), "scout")
        self.request("/api/agents/scout", "DELETE")
        self.assertEqual(next(a["reports_to"] for a in self.db.agents() if a["id"]=="forge"), "atlas")

    def test_auto_delegation_and_unavailable_supervisor(self):
        self.runtime.models.add("lead:latest")
        scout = next(a for a in self.db.agents() if a["id"]=="scout")
        self.request("/api/agents/scout", "PUT", {**scout,"model":"lead"})
        data = dict(name="Nova", role="Writer", instructions="Write.", model="tiny", reports_to="scout")
        nova = self.request("/api/agents", "POST", data)["id"]
        key = self.request("/api/missions", "POST", {"brief":"Compose a report."})["id"]
        self.wait_for(lambda: self.db.run(key)["status"] == "completed")
        calls = [(s["agent"],s["stage"]) for s in self.db.run(key)["steps"]]
        self.assertIn(("Scout","Delegation"), calls)
        self.assertIn(("Nova","Assignment"), calls)
        self.assertIn(("Scout","Team report"), calls)
        self.runtime.models.remove("lead:latest")
        for target in (nova, "auto"):
            key = self.request("/api/missions", "POST", {"brief":"Hello", "agent":target})["id"]
            self.wait_for(lambda: self.db.run(key)["status"] == "completed")
            saved = self.db.run(key)
            self.assertIn(nova, {a["id"] for a in saved["crew"]})
            lead = next(a for a in saved["crew"] if a["id"]=="scout")
            self.assertEqual((lead["model"],lead["configured_model"]),("tiny:latest","lead:latest"))
            self.assertTrue(any("Scout" in n["detail"] for n in saved["notices"]))

    def test_legacy_database_migration_preserves_agents_and_old_missions(self):
        path = self.path.with_name("legacy.sqlite3")
        old_crew = [{k:v for k,v in a.items() if k!="reports_to"} for a in self.db.agents()]
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE agents(id TEXT PRIMARY KEY,name TEXT UNIQUE,role TEXT,
                       instructions TEXT,kind TEXT,model TEXT,created TEXT)""")
            for a in old_crew:
                db.execute("INSERT INTO agents VALUES(:id,:name,:role,:instructions,:kind,:model,:created)", a)
            db.execute("""CREATE TABLE runs(id TEXT PRIMARY KEY,brief TEXT,crew TEXT,status TEXT,
                       created TEXT,finished TEXT,result TEXT,error TEXT)""")
            db.execute("INSERT INTO runs VALUES('old','A brief',?,'completed','yesterday',NULL,'done','')",
                       (json.dumps(old_crew),))
        migrated = Store(path,"tiny:latest")
        self.assertEqual([a["reports_to"] for a in migrated.agents()], [None,"atlas","atlas","atlas"])
        self.assertEqual(migrated.run("old")["crew"][2]["reports_to"], "atlas")
        with migrated.db() as db:
            db.execute("UPDATE agents SET reports_to='scout' WHERE id='forge'")
        reopened = Store(path,"tiny:latest")
        self.assertEqual(reopened.agents()[2]["reports_to"], "scout")
        self.assertEqual(reopened.run("old")["crew"][2]["reports_to"], "atlas")

    def finish(self, **data):
        key = self.request("/api/missions", "POST", data)["id"]
        self.wait_for(lambda: self.db.run(key)["status"] in ("completed","failed"))
        saved = self.db.run(key)
        self.assertEqual(saved["status"], "completed", saved["error"])
        return saved

    def test_assigned_skill_reaches_only_its_agent_and_uses_launch_revision(self):
        skill = "lesson-design"
        first = "# Lesson design\nUse a moon notebook in every worked example."
        second = "# Lesson design\nUse a volcano notebook in every worked example."
        doc = self.request("/api/skills", "POST", {"id": skill, "markdown": first})
        forge = next(a for a in self.db.agents() if a["id"] == "forge")
        self.request("/api/agents/forge", "PUT", {**forge, "skill_ids": [skill]})
        self.runtime.offline = True
        url = "/api/missions/" + self.request("/api/missions", "POST", {
            "brief": "Teach a short lesson.", "agent": "forge", "output_mode": "text"})["id"]
        self.wait_for(lambda: self.request(url)["status"] == "waiting")
        self.request("/api/skills/" + skill, "PUT", {"markdown": second, "revision": doc["revision"]})
        with self.assertRaises(HTTPError) as err:
            self.request("/api/skills/" + skill, "PUT", {"markdown": first, "revision": doc["revision"]})
        self.assertEqual(err.exception.code, 409)
        prompts = []
        self.runtime.reply = lambda payload: prompts.append(payload["messages"][0]["content"])
        self.runtime.offline = False
        self.wait_for(lambda: self.request(url)["status"] == "completed")
        crew = self.request(url)["crew"]
        self.assertEqual(next(a for a in crew if a["id"] == "forge")["skills"][0]["markdown"], first)
        self.assertTrue(any(p.startswith("Software engineer") for p in prompts))
        self.assertTrue(any(p.startswith("Mission manager") for p in prompts))
        for prompt in prompts:
            self.assertEqual(first in prompt, prompt.startswith("Software engineer"))
            self.assertNotIn(second, prompt)
        current = self.finish(brief="Teach another lesson.", agent="forge", output_mode="text")
        self.assertEqual(current["crew"][1]["skills"][0]["markdown"], second)
        self.assertTrue(any(second in p for p in prompts))

    def test_skill_defaults_validation_and_disk_edits(self):
        workspace = self.request("/api/workspace")
        forge = next(a for a in workspace["agents"] if a["id"] == "forge")
        self.assertEqual(forge["skill_ids"], ["software-development"])
        self.assertIn("software-development", {skill["id"] for skill in workspace["skills"]})
        self.request("/api/agents/forge", "PUT", {**forge, "skill_ids": []})
        self.request("/api/agents/forge", "PUT", {k:v for k,v in forge.items() if k != "skill_ids"})
        with self.assertRaises(HTTPError) as missing:
            self.request("/api/agents/forge", "PUT", {**forge, "name": "Other", "skill_ids": ["missing"]})
        self.assertEqual(missing.exception.code, 400)
        saved = next(a for a in self.db.agents() if a["id"] == "forge")
        self.assertEqual((saved["name"], saved["skill_ids"]), ("Forge", []))
        for key in ("../escape", "nul", "Mixed Case"):
            with self.subTest(key=key), self.assertRaises(HTTPError) as invalid:
                self.request("/api/skills", "POST", {"id": key, "markdown": "# Example"})
            self.assertEqual(invalid.exception.code, 400)
        key = "software-development"
        changed = "# Build an example\r\nExplain what it prints."
        self.db.skills.path(key).write_bytes(changed.encode("utf-8"))
        self.assertEqual(self.request("/api/skills/" + key)["markdown"], changed)
        self.assertEqual(Store(self.path, "tiny:latest").skills.read(key)["markdown"], changed)

    def test_browser_failures_return_to_the_builder_and_frozen_tests_rerun(self):
        broken = "<button id='run'>Run</button><output>broken</output>"
        fixed = broken.replace("broken","fixed")
        fence = chr(96)*3
        def block(html):
            return "# index.html\n"+fence+"html\n"+html+"\n"+fence
        cases = [{"name":f"Case {key}", "actions":[{"action":"key","target":"","value":key}],
                  "result":"output","expected":key} for key in "123"]
        repairs = []
        def reply(payload):
            if "cases" in payload.get("format",{}).get("properties",{}):
                return json.dumps({"cases":cases})
            message = payload["messages"][-1]["content"]
            if message.startswith("Your assignment"):
                return block(broken)
            if "Fix browser failures from" in message:
                repairs.append(payload["messages"])
                return block(fixed)
        def browser(files, entry, plan, control):
            self.assertEqual(plan["cases"],cases)
            self.assertEqual(entry,"index.html")
            return ("passed", ["PASS: changed value"]) if "fixed" in files[entry] else ("failed", ["FAIL: observed broken"])
        self.runtime.reply = reply
        with patch("workforce.browser_qa.test_browser", side_effect=browser) as calls:
            saved = self.finish(brief="Create an interactive page.",agent="forge",expected=["index.html"],output_mode="files")
        self.assertEqual(calls.call_count,2)
        self.assertEqual(saved["verification"],"passed")
        self.assertEqual([c["status"] for c in saved["checks"]],["failed","passed"])
        first,last = [json.loads(c["output"]) for c in saved["checks"]]
        self.assertEqual(first["suite_sha256"],last["suite_sha256"])
        self.assertNotEqual(first["build_sha256"],last["build_sha256"])
        self.assertIn("observed broken",repairs[0][-1]["content"])
        self.assertEqual([(s["agent"],s["stage"]) for s in saved["steps"] if s["stage"].startswith("Browser")],
                         [("Sage","Browser test plan"),("Sage","Browser QA"),("Forge","Browser repair"),("Sage","Browser QA")])
        with ZipFile(io.BytesIO(self.request("/api/missions/"+saved["id"]+"/files.zip"))) as archive:
            self.assertEqual(archive.read("index.html").decode().strip(),fixed)

    def test_web_qa_does_not_pass_an_unavailable_runner(self):
        from workforce.browser_qa import validate_cases
        with self.assertRaises(ValueError):
            validate_cases({"cases":[]})
        fence = chr(96)*3
        cases = [{"name":key,"actions":[{"action":"key","value":key}],
                  "result":"output","expected":key} for key in "123"]
        def reply(payload):
            if "cases" in payload.get("format",{}).get("properties",{}):
                return json.dumps({"cases":cases})
            if payload["messages"][-1]["content"].startswith("Your assignment"):
                return "# index.html\n"+fence+"html\n<button>1</button>\n"+fence
        self.runtime.reply = reply
        with patch("workforce.browser_qa.test_browser",return_value=("skipped",["No local browser."])):
            key=self.request("/api/missions","POST",{"brief":"Create an app","agent":"forge","expected":["index.html"]})["id"]
            self.wait_for(lambda:self.db.run(key)["status"]=="failed")
        self.assertEqual(self.db.run(key)["verification"],"skipped")
        self.assertIn("No local browser",self.db.run(key)["error"])

    def test_browser_repair_exhaustion_keeps_failed_verdict(self):
        cases = [{"name":k,"actions":[{"action":"key","value":k}],"result":"output","expected":k}
                 for k in ("1","2","3")]
        frag = chr(96)*3
        html = "# index.html\n"+frag+"html\n<button>1</button>\n"+frag
        def reply(payload):
            if "cases" in payload.get("format",{}).get("properties",{}):
                return json.dumps({"cases":cases})
            message = payload["messages"][-1]["content"]
            if message.startswith("Your assignment") or message.startswith("Fix browser failures"):
                return html
        self.runtime.reply = reply
        with patch("workforce.browser_qa.MAX_REPAIRS",1), patch("workforce.browser_qa.test_browser",
                return_value=("failed",["FAIL: wrong visible value"])) as checks:
            key=self.request("/api/missions","POST",{"brief":"Build a simple app","expected":["index.html"],"agent":"forge"})["id"]
            self.wait_for(lambda:self.db.run(key)["status"]=="failed")
        self.assertEqual(checks.call_count,2)
        saved=self.db.run(key)
        self.assertEqual(saved["verification"],"failed")
        self.assertEqual([c["status"] for c in saved["checks"]],["failed","failed"])
        self.assertTrue(any(s["stage"]=="Browser repair" and s["agent"]=="Forge" for s in saved["steps"]))
        with patch("workforce.browser_qa.test_browser",return_value=("passed",["PASS: reproduced cases"])):
            rerun=self.finish(brief=saved["brief"],agent="forge",expected=["index.html"],repeat_of=key)
        self.assertEqual(rerun["qa_config"]["cases"],cases)
        self.assertFalse(any(s["stage"]=="Browser test plan" for s in rerun["steps"]))

    def test_invalid_plan_retry_then_fallback(self):
        for bad in ("not JSON", '{"assignments":[]}', '{"assignments":[{"agent":"ghost","task":"x"}]}',
                    '{"assignments":[{"agent":"Forge","task":"a"},{"agent":"Forge","task":"b"}]}'):
            with self.subTest(bad=bad):
                self.runtime.reply = lambda data: bad if "format" in data else None
                saved = self.finish(brief="Write a note.",agent="forge")
                self.assertEqual([s["status"] for s in saved["steps"][:2]], ["invalid","invalid"])
                self.assertTrue(any("fallback plan" in n["detail"] for n in saved["notices"]))
                self.assertEqual(saved["steps"][2]["agent"],"Forge")

    def test_long_brief_sources_and_handoff_include_middle_and_end(self):
        markers = ("MIDDLE_REQUIREMENT","LAST_CORRECTION","SOURCE_END")
        read = set()
        def reply(data):
            system, message = data["messages"]
            if system["content"].startswith("Summarize"):
                found = [m for m in markers if m in message["content"]]
                read.update(found)
                return "Summary " + " ".join(found)
        self.runtime.reply = reply
        brief = "a"*31000 + markers[0] + "b"*32000 + markers[1]
        source = {"name":"notes.txt","text":"x"*12000+markers[2]}
        saved = self.finish(brief=brief, sources=[source],agent="scout",output_mode="text")
        self.assertEqual(read,set(markers))
        self.assertEqual(saved["brief"],brief)
        self.assertEqual(saved["sources"],[source])
        self.assertTrue(all(m in self.runtime.prompts[-1] for m in markers))
        self.assertTrue(any("summaries" in n["detail"] for n in saved["notices"]))
        for data in ({"brief":"a"*64001},{"brief":"test","sources":[{"name":"x","text":"x"*128001}]}):
            with self.assertRaises(HTTPError) as err:
                self.request("/api/missions","POST",data)
            self.assertEqual(err.exception.code,400)

    def test_repaired_files_final_only_conflict_and_missing_output(self):
        fence = chr(96)*3
        def block(name, code):
            return f"File: {name}\n{fence}python\n{code}\n{fence}\n"
        def reply(data):
            prompt = data["messages"][-1]["content"]
            if "format" in data:
                return None
            if prompt.startswith("Give the actual"):
                return block("main.py","if") + block("final.py","answer=42")
            if prompt.startswith("Your assignment"):
                return block("main.py","answer=1")
            if prompt.startswith("Supply the missing"):
                return block("extra.py","value=2")
        self.runtime.reply = reply
        saved = self.finish(brief="Create the named files.", agent="forge",expected=["final.py","extra.py","absent.py"])
        self.assertTrue(saved["needs_review"])
        self.assertIn("Missing required file: absent.py",saved["inspection"])
        self.assertTrue(any("Conflicting version of main.py" in n["detail"] for n in saved["notices"]))
        with ZipFile(io.BytesIO(self.request("/api/missions/"+saved["id"]+"/files.zip"))) as archive:
            self.assertEqual(set(archive.namelist()), {"main.py","extra.py","final.py"})
            self.assertEqual(archive.read("main.py"),b"answer=1\n")

    def test_import_inspection_and_missing_test_import(self):
        files = [{"name":"main.py","check_result":"Python syntax passed","content":"import missing_dependency_apollo\n"},
                 {"name":"test_main.py","check_result":"Python syntax passed","content":"def test_double():\n    assert double(2)==4\n"}]
        issues = inspect_files(files)
        self.assertTrue(any("missing_dependency_apollo" in s for s in issues))
        self.assertTrue(any("'double'" in s for s in issues))
        files.append({"name":"double.py","check_result":"Python syntax passed","content":"def double(n): return n * 2\n"})
        fixed = list(sibling_import_repairs(files))
        self.assertEqual(fixed[0][2],["from double import double"])
        files.append({**files[-1],"name":"other.py"})
        self.assertEqual(list(sibling_import_repairs(files)),[])

    def test_length_continuation_and_call_deadline(self):
        def continuation(data):
            if "format" in data:
                return None
            if len(data["messages"]) == 4:
                return "tail"
            return {"message":{"content":"head "},"done_reason":"length","eval_count":1}
        self.runtime.reply = continuation
        run = self.finish(brief="Draft prose", agent="scout",output_mode="text")
        self.assertEqual(run["result"],"head tail")
        held,release = threading.Event(),threading.Event()
        def stall(data):
            held.set()
            release.wait(6)
            return "late"
        self.engine.ollama.timeout = 1
        self.runtime.reply = stall
        try:
            key = self.engine.submit({"brief":"Test timeout"})["id"]
            self.assertTrue(held.wait(2))
            self.wait_for(lambda: self.db.run(key)["status"] == "failed")
            self.assertIn("deadline",self.db.run(key)["error"])
        finally:
            release.set()

    def test_resume_reuses_completed_assignments_and_artifacts(self):
        run = self.finish(brief="Create sum_two.py and test_sum_two.py",agent="forge")
        key = run["id"]
        self.assertEqual(run["expected"],["sum_two.py","test_sum_two.py"])
        self.stop_worker()
        with self.db.db() as db:
            db.execute("DELETE FROM steps WHERE run_id=? AND stage='Final review'",(key,))
            db.execute("UPDATE runs SET status='running',result='',finished=NULL WHERE id=?",(key,))
        self.engine.store = Store(self.path,"tiny:latest")
        self.engine.stopping.clear()
        self.engine.start()
        self.addCleanup(self.engine.stop)
        self.runtime.prompts.clear()
        self.wait_for(lambda: self.db.run(key)["status"] == "completed")
        self.assertEqual(len(self.db.run(key)["artifacts"]),2)
        self.assertEqual(len(self.runtime.prompts),1)
        self.assertIn("Give the actual deliverable",self.runtime.prompts[0])

    def test_waiting_without_weights_and_cancelling_blocked_request(self):
        self.runtime.models.clear()
        key = self.engine.submit({"brief":"Cancel this when waiting."})["id"]
        self.wait_for(lambda: self.db.run(key)["status"] == "waiting")
        self.engine.cancel(key)
        self.runtime.models.add("tiny:latest")
        gate = threading.Event()
        entered = threading.Event()
        def reply(data):
            if "hold this call" in data["messages"][-1]["content"]:
                entered.set()
                gate.wait(10)
                return "late"
        self.runtime.reply = reply
        try:
            key = self.engine.submit({"brief":"hold this call"})["id"]
            self.assertTrue(entered.wait(3))
            self.engine.cancel(key)
            self.finish(brief="Next mission",agent="scout")
            self.assertFalse(gate.is_set())
            self.assertEqual(self.db.run(key)["status"],"cancelled")
            self.assertFalse(self.db.run(key)["artifacts"])
        finally:
            gate.set()

    def test_two_missions_and_parallel_independent_specialists(self):
        self.stop_worker()
        self.engine.stopping.clear()
        self.engine.start()
        self.addCleanup(self.engine.stop)
        held, release = threading.Event(), threading.Event()
        rendezvous = threading.Barrier(2)
        def reply(data):
            prompt = data["messages"][-1]["content"]
            if "hold mission slot" in prompt:
                held.set()
                release.wait(10)
                return "late"
            if "format" in data:
                return json.dumps({"assignments":[{"agent":a,"task":"distinct work","independent":True}
                                     for a in ("Scout","Forge","Sage")]})
            if prompt.startswith("Your assignment") and not data["messages"][0]["content"].startswith("Quality reviewer"):
                rendezvous.wait(3)
                return data["messages"][0]["content"].splitlines()[0]+" contribution"
        self.runtime.reply = reply
        try:
            key = self.engine.submit({"brief":"hold mission slot"})["id"]
            self.assertTrue(held.wait(3))
            saved = self.finish(brief="Parallel independent work")
            reviewer = next(p for p in self.runtime.prompts if "Research analyst contribution" in p and "Software engineer contribution" in p)
            self.assertIn("Your assignment",reviewer)
            self.assertEqual(len(saved["steps"]),5)
            self.engine.cancel(key)
        finally:
            release.set()

    def test_no_tests_all_skipped_and_noninteractive_failure(self):
        fence = chr(96)*3
        for name, source, code, verdict in [
            ("main.py","x=1",3,"skipped"),
            ("test_none.py","import unittest\n@unittest.skip('later')\nclass T(unittest.TestCase):\n def test_it(self): pass",3,"skipped"),
            ("test_input.py","import unittest\nclass T(unittest.TestCase):\n def test_it(self): input()",1,"failed")
        ]:
            self.runtime.reply = lambda data: None if "format" in data else f"#### {name}\n{fence}python\n{source}\n{fence}"
            run = self.finish(brief="Make files",agent="forge",output_mode="files")
            self.assertEqual(run["verification"],"untested")
            self.assertEqual(verify(self.path,run["id"],None,3),code)
            self.assertEqual(self.db.run(run["id"])["verification"],verdict)

    def test_sources_validate_public_addresses_and_extract_text(self):
        for url in ("file:///tmp/notes","http://example.org","https://127.0.0.1/"):
            with self.assertRaises(ValueError):
                read_url(url)
        parser = VisibleText()
        parser.feed("<p>Visible</p><script>hidden</script><p>text</p>")
        self.assertEqual(parser.parts,["Visible","text"])


if __name__ == "__main__":
    unittest.main()
