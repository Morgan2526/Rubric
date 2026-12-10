"""Local mission orchestration, model pulls, and generated project files."""
import json
import re
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from itertools import groupby

from .artifacts import artifacts_from, filename, inspect_files, named_blocks, sibling_import_repairs
from .ollama import ChatControl, IncompleteAnswer, Offline, Stopped, model_tag
from .store import now, uid
from . import browser_qa


BRIEF_LIMIT = 64000
SOURCE_LIMIT = 128000


class InvalidPlan(ValueError):
    pass


def field(data, key, limit):
    value = data.get(key)
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ValueError(f"Enter {key} between 1 and {limit} characters.")
    return value.strip()


def handoff(outputs):
    return "\n\n".join(name + "\n" + answer for name, answer in outputs) or "No previous assignments."


class Engine:
    def __init__(self, store, ollama, workers=2):
        self.store = store
        self.ollama = ollama
        self.workers = workers
        self.wake = threading.Event()
        self.stopping = threading.Event()
        self.lock = threading.Lock()
        self.active = {}
        self.threads = []

    def start(self):
        for i in range(self.workers):
            thread = threading.Thread(target=self.worker, daemon=True, name=f"mission-worker-{i+1}")
            self.threads.append(thread)
            thread.start()

    def stop(self):
        self.stopping.set()
        self.wake.set()
        with self.lock:
            for control in self.active.values():
                control.cancel()
        for thread in self.threads:
            thread.join()

    def notice(self, key, kind, detail):
        with self.store.db() as db:
            db.execute("INSERT OR IGNORE INTO notices VALUES(?,?,?)", (key,kind,detail))

    def available(self):
        return {m["name"] for m in self.ollama.inventory()}

    def save_agent(self, data, key=None):
        agent_name = field(data, "name", 40)
        role = field(data, "role", 80)
        instructions = field(data, "instructions", 2500)
        model = model_tag(field(data, "model", 160))
        new_id = key or uid()
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM agents WHERE id=?", (key,)).fetchone()
            if key and not row:
                raise LookupError("Agent not found.")
            if (not row or model != row["model"]) and model not in self.available():
                raise ValueError("Pull this model in Model library before assigning it.")
            root = db.execute("SELECT id FROM agents WHERE kind='manager'").fetchone()[0]
            parent = data.get("reports_to", row["reports_to"] if row else root)
            if new_id == root:
                if parent is not None:
                    raise ValueError("The mission manager is at the top of the workforce.")
            else:
                if not isinstance(parent, str) or not db.execute("SELECT 1 FROM agents WHERE id=?", (parent,)).fetchone():
                    raise ValueError("Choose an existing agent to report to.")
                cycle = db.execute("""WITH RECURSIVE supervisors(id,reports_to) AS (
                    SELECT id,reports_to FROM agents WHERE id=? UNION
                    SELECT a.id,a.reports_to FROM agents a JOIN supervisors s ON a.id=s.reports_to
                    ) SELECT 1 FROM supervisors WHERE id=?""", (parent, new_id)).fetchone()
                if cycle:
                    raise ValueError("An agent cannot report to itself or someone on its own team.")
            if row:
                db.execute("UPDATE agents SET name=?,role=?,instructions=?,model=?,reports_to=? WHERE id=?",
                           (agent_name, role, instructions, model, parent, key))
            else:
                db.execute("""INSERT INTO agents(id,name,role,instructions,kind,model,created,reports_to)
                    VALUES(?,?,?,?,?,?,?,?)""", (new_id, agent_name, role, instructions, "custom", model, now(), parent))
            if "skill_ids" in data:
                docs = self.store.skills.snapshot(data["skill_ids"])
                db.execute("UPDATE agents SET skill_ids=? WHERE id=?",
                           (json.dumps([doc["id"] for doc in docs]), new_id))
        return {"id": new_id}

    def remove_agent(self, key):
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            agent = db.execute("SELECT kind,reports_to FROM agents WHERE id=?", (key,)).fetchone()
            if not agent:
                raise LookupError("Agent not found.")
            if agent["kind"] == "manager":
                raise ValueError("The workspace needs its mission manager.")
            db.execute("UPDATE agents SET reports_to=? WHERE reports_to=?", (agent["reports_to"], key))
            db.execute("DELETE FROM agents WHERE id=?", (key,))

    def submit(self, data):
        brief = field(data, "brief", BRIEF_LIMIT)
        target = data.get("agent") or "auto"
        agents = self.store.agents()
        manager = next(a for a in agents if a["kind"] == "manager")
        by_id = {a["id"]: a for a in agents}
        crew = [manager]
        if target == "auto":
            crew.extend(a for a in agents if a["id"] != manager["id"])
        else:
            if not isinstance(target, str) or target not in by_id or target == manager["id"]:
                raise ValueError("Choose an existing specialist for this mission.")
            chain = []
            member = by_id[target]
            while member["reports_to"]:
                chain.append(member)
                member = by_id[member["reports_to"]]
            crew.extend(reversed(chain))
        if len(crew) == 1:
            raise ValueError("Add a specialist in Agents first.")
        sources = data.get("sources", [])
        if not isinstance(sources, list) or len(sources) > 16:
            raise ValueError("Attach at most 16 text sources.")
        clean = []
        for source in sources:
            if not isinstance(source, dict):
                raise ValueError("Each source needs a name and text.")
            clean.append(dict(name=field(source,"name",512), text=field(source,"text",SOURCE_LIMIT)))
        if sum(len(s["text"]) for s in clean) > SOURCE_LIMIT:
            raise ValueError(f"Attached sources may contain up to {SOURCE_LIMIT:,} characters combined.")
        expected = data.get("expected", [])
        if not isinstance(expected, list) or len(expected) > 64 or any(not filename(n) for n in expected):
            raise ValueError("Use up to 64 relative filenames for required files.")
        expected = list(dict.fromkeys(filename(n) for n in expected))
        mode = data.get("output_mode", "auto")
        if mode not in ("auto","text","files") or (mode == "text" and expected):
            raise ValueError("Select a file deliverable when requesting filenames.")
        if not expected and mode != "text":
            # Recognize explicit filename lists such as "Create a.py and test_a.py".
            # Filenames mentioned as inputs elsewhere in the brief are not requirements.
            path = r"[`\w./-]+\.[A-Za-z0-9]{1,10}`?"
            for match in re.finditer(r"\b(?:create|write|return|generate|deliver|provide)\s+(" +
                                     path + r"(?:(?:\s*,\s*(?:and\s+)?|\s+and\s+)"+path+r")*)", brief,re.I):
                for token in re.findall(path,match[1]):
                    name = filename(token.strip("`"))
                    if name and name not in expected:
                        expected.append(name)
        key = uid()
        config = {}
        previous = data.get("repeat_of")
        if previous:
            prior = self.store.run(previous)
            config["repeat_of"] = previous
            if prior["brief"] == brief:
                suites = prior["qa_config"].get("suites", {})
                if not suites and prior["verification"] == "passed":
                    suites = {f["name"]:f["content"] for f in self.store.rows(
                        "SELECT name,content FROM artifacts WHERE run_id=?", (previous,))
                        if re.fullmatch(r"test_[\w-]+\.html",f["name"])
                        and 'id="results"' in f["content"] and 'id="summary"' in f["content"]}
                config["suites"] = suites
                if prior["qa_config"].get("cases"):
                    config["cases"] = prior["qa_config"]["cases"]
        repair_model = data.get("repair_model")
        if repair_model:
            config["repair_model"] = model_tag(repair_model)
            if config["repair_model"] not in self.available():
                raise ValueError("Choose an installed local repair model.")
        with self.store.skills.lock:
            for agent in crew:
                agent["skills"] = self.store.skills.snapshot(agent["skill_ids"])
            if mode != "text" and (config.get("suites") or any(p.lower().endswith((".html",".htm")) for p in expected)):
                reviewer = next((a for a in agents if a["kind"] == "review"), manager).copy()
                reviewer["skills"] = self.store.skills.snapshot(reviewer["skill_ids"])
                config["reviewer"] = reviewer
        with self.store.db() as db:
            db.execute("""INSERT INTO runs(id,brief,crew,status,created,target,sources,expected,output_mode,qa_config)
                       VALUES(?,?,?,'queued',?,?,?,?,?,?)""",
                       (key,brief,json.dumps(crew),now(),target,json.dumps(clean),json.dumps(expected),mode,json.dumps(config)))
        self.wake.set()
        return {"id": key}

    def prepare_models(self, key, crew):
        models = self.ollama.inventory()
        if not models:
            raise Offline("Waiting for an installed local chat model. Pull one in Model library.")
        available = {m["name"] for m in models}
        default = crew[0].get("configured_model",crew[0]["model"])
        if default not in available:
            default = min(models, key=lambda m: (m["size"],m["name"]))["name"]
        for agent in crew:
            preferred = agent.get("configured_model", agent["model"])
            model = preferred if preferred in available else default
            if model != preferred:
                self.notice(key,"info",f"{agent['name']} used {model} because {preferred} was unavailable.")
                agent["configured_model"] = preferred
            agent["model"] = model
        with self.store.db() as db:
            db.execute("UPDATE runs SET crew=? WHERE id=? AND status='running'", (json.dumps(crew),key))

    def cancel(self, key):
        with self.store.db() as db:
            if not db.execute("UPDATE runs SET status='cancelled',finished=? WHERE id=? AND status IN ('queued','waiting','running')",
                              (now(), key)).rowcount:
                raise ValueError("This mission is already finished.")
            db.execute("UPDATE steps SET status='cancelled',finished=? WHERE run_id=? AND status='running'", (now(), key))

        with self.lock:
            if key in self.active:
                self.active[key].cancel()
        self.wake.set()

    def resume(self, key):
        """Resume a timed-out mission using its saved generation and test checkpoints."""
        with self.store.db() as db:
            if not db.execute("UPDATE runs SET status='queued',retry_after=0,finished=NULL,error='' "
                              "WHERE id=? AND status='failed' AND (error LIKE '%deadline%' OR "
                              "error LIKE '%timed out%' OR error LIKE 'Browser verification incomplete.%')",
                              (key,)).rowcount:
                raise ValueError("Only a mission interrupted by a timeout or unavailable browser can resume.")
        self.wake.set()
        return {"id":key}

    def worker(self):
        while not self.stopping.is_set():
            self.wake.clear()
            with self.store.db() as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("""SELECT id FROM runs WHERE status='queued'
                    OR (status='waiting' AND retry_after<=?) ORDER BY rowid LIMIT 1""",(time.time(),)).fetchone()
                if row:
                    db.execute("UPDATE runs SET status='running',error='' WHERE id=?", (row[0],))
            if not row:
                self.wake.wait(1)
                continue
            key = row[0]
            control = ChatControl()
            with self.lock:
                self.active[key] = control
                if self.stopping.is_set():
                    control.cancel()
            try:
                final = self.execute(key)
                with self.store.db() as db:
                    db.execute("UPDATE runs SET status='completed',result=?,finished=? WHERE id=? AND status='running'", (final, now(), key))
            except Stopped:
                pass
            except Offline as exc:
                with self.store.db() as db:
                    db.execute("UPDATE steps SET status='interrupted',finished=? WHERE run_id=? AND status='running'", (now(),key))
                    db.execute("UPDATE runs SET status='waiting',retry_after=?,error=? WHERE id=? AND status='running'",
                               (time.time()+3,str(exc),key))
            except Exception as exc:
                with self.store.db() as db:
                    db.execute("UPDATE steps SET status='failed',finished=? WHERE run_id=? AND status='running'", (now(), key))
                    db.execute("UPDATE runs SET status='failed',error=?,finished=? WHERE id=? AND status='running'", (str(exc), now(), key))
            finally:
                with self.lock:
                    self.active.pop(key, None)

    def step(self, key, agent, stage, assignment, prompt, schema=None, references=(), collect=False, repair=None,
             fresh=False):
        saved = self.store.rows("""SELECT output FROM steps WHERE run_id=? AND agent=? AND stage=?
            AND assignment=? AND status IN ('completed','invalid') ORDER BY id DESC LIMIT 1""",(key,agent["name"],stage,assignment))
        if saved:
            return saved[0]["output"]
        with self.store.db() as db:
            cursor = db.execute("""INSERT INTO steps(run_id,agent,model,stage,assignment,status,started)
                SELECT ?,?,?,?,?,'running',? WHERE EXISTS(SELECT 1 FROM runs WHERE id=? AND status='running')""",
                (key, agent["name"], agent["model"], stage, assignment, now(), key))
            if not cursor.rowcount:
                raise Stopped()
            step_id = cursor.lastrowid
        prior = self.store.rows("""SELECT assignment,output FROM steps WHERE run_id=? AND agent=?
            AND status='completed' ORDER BY id DESC LIMIT 5""", (key, agent["name"]))
        history = []
        for turn in reversed([] if fresh else prior):
            history.extend([{"role": "user", "content": turn["assignment"]},
                            {"role": "assistant", "content": turn["output"]}])
        try:
            answer, tokens = self.ollama.chat(agent, prompt, schema, history, control=self.active.get(key), source_edit=fresh,
                references=references, on_digest=lambda: self.notice(key,"info",
                    f"{agent['name']} used summaries of the full input for {stage}. Original material is saved in this report."))
        except IncompleteAnswer as exc:
            with self.store.db() as db:
                db.execute("UPDATE steps SET status='failed',output=?,finished=? WHERE id=? AND status='running'",
                           (str(exc),now(),step_id))
            raise
        with self.store.db() as db:
            if not db.execute("UPDATE steps SET output=?,tokens=?,status='completed',finished=? WHERE id=? AND status='running'",
                              (answer, tokens, now(), step_id)).rowcount:
                raise Stopped()
            if collect:
                issues = []
                blocks = list(named_blocks(answer, issues))
                if stage == "Browser repair":
                    blocks = browser_qa.repair_blocks(answer, blocks, repair, db, key, issues)
                for name, content, evidence in blocks:
                    paths = [r[0].casefold() for r in db.execute("SELECT name FROM artifacts WHERE run_id=?", (key,))]
                    folded = name.casefold()
                    if any(p.startswith(folded + "/") or folded.startswith(p + "/") for p in paths):
                        issues.append(f"{name} conflicts with a file or folder already in the ZIP. Its content is in the timeline.")
                        continue
                    existing = db.execute("SELECT * FROM artifacts WHERE run_id=? AND name=? COLLATE NOCASE",
                                          (key,name)).fetchone()
                    if existing:
                        name = existing["name"]
                        if existing["content"] == content:
                            continue
                        improves = "syntax failed" in existing["check_result"] and "syntax passed" in evidence
                        allowed = [repair] if isinstance(repair,str) else (repair or [])
                        if not improves and not (name.casefold() in {p.casefold() for p in allowed} and "syntax failed" not in evidence):
                            issues.append(f"Conflicting version of {name} from {agent['name']}. The ZIP keeps the earlier version. Both appear in the timeline.")
                            continue
                    db.execute("INSERT OR REPLACE INTO artifacts(run_id,name,content,check_result,author_id) VALUES(?,?,?,?,?)",
                               (key,name,content,evidence,agent["id"]))
                    db.execute("UPDATE runs SET verification='untested' WHERE id=?", (key,))
                for issue in issues:
                    db.execute("INSERT OR IGNORE INTO notices VALUES(?,?,?)", (key,"warning",issue))
        return answer

    def plan(self, key, lead, reports, prompt, required, references):
        people = {agent["name"]: agent for agent in reports}
        schema = {"type": "object", "required": ["assignments"], "properties": {"assignments": {
            "type": "array", "minItems": 1 if required else 0, "maxItems": len(reports), "items": {"type": "object",
            "required": ["agent", "task"], "properties": {"agent": {"type": "string", "enum": list(people)},
            "task": {"type": "string"}, "independent":{"type":"boolean"}}}}}}
        for attempt in range(2):
            stage = "Delegation" if not attempt else "Retry delegation"
            try:
                answer = self.step(key, lead, stage, "Assign work to direct reports.", prompt, schema, references)
                return self.validate_plan(answer, people, required)
            except (IncompleteAnswer, json.JSONDecodeError, InvalidPlan) as exc:
                with self.store.db() as db:
                    db.execute("UPDATE steps SET status='invalid' WHERE run_id=? AND agent=? AND stage=? AND status='completed'",
                               (key,lead["name"],stage))
                prompt += f"\nRepair the plan. {exc} Use each listed name at most once and supply a nonempty task."
        selected = sorted(reports, key=lambda a: a["kind"] == "review") if required else []
        self.notice(key, "info", f"{lead['name']} used the fallback plan after two invalid plans. Assigned: "
                    + (", ".join(a["name"] for a in selected) or "lead completes the task"))
        return [(a, f"Apply your role as {a['role']} to the mission and your supervisor's responsibility.", False) for a in selected]

    @staticmethod
    def validate_plan(answer, people, required):
        plan = json.loads(answer)
        assignments = plan.get("assignments") if isinstance(plan, dict) else None
        error = "The model returned invalid assignments."
        if not isinstance(assignments, list) or (required and not assignments) or len(assignments) > len(people):
            raise InvalidPlan(error)
        seen = set()
        work = []
        for item in assignments:
            if not isinstance(item, dict):
                raise InvalidPlan(error)
            name, task = item.get("agent"), item.get("task")
            if not isinstance(name, str) or name not in people or name in seen or not isinstance(task, str) or not task.strip():
                raise InvalidPlan(error)
            seen.add(name)
            work.append((people[name], task.strip(), item.get("independent") is True))
        return sorted(work, key=lambda pair: pair[0]["kind"] == "review")

    def execute(self, key):
        run = self.store.run(key)
        self.prepare_models(key, run["crew"])
        root, *crew = run["crew"]
        brief = run["brief"]
        material = ["Mission brief:\n" + brief]
        material.extend(f"Reference supplied by user ({s['name']}):\n{s['text']}" for s in run["sources"])
        if run["expected"]:
            material.append("Required output paths: " + ", ".join(run["expected"]))
        file_requested = run["output_mode"] == "files" or run["expected"] or (
            run["output_mode"] == "auto" and re.search(r"\b(?:create|write|build|implement|generate)\b.{0,160}\b(?:script|code|program|files?|module|app|tests?|\.py)\b", brief,re.I|re.S))
        prose = re.search(r"\b(checklist|summary|essay|email|outline)\b",brief,re.I)
        collect = run["output_mode"] != "text" and (file_requested or not prose)
        file_format = (" For each requested file give its full relative path as a Markdown heading immediately "
                       "followed by a fenced code block. Include every needed local module. For Python, prefer the "
                       "standard library and write tests that run without prompting for input.")
        by_id = {a["id"]: a for a in run["crew"]}
        children = {}
        for agent in crew:
            children.setdefault(agent["reports_to"], []).append(agent)

        def branch_description(lead):
            def capabilities(agent):
                names = ", ".join(s["name"] for s in agent.get("skills", []))
                return agent["role"] + ("; skills: " + names if names else "")
            members = []
            pending = list(children.get(lead["id"], ()))
            while pending:
                member = pending.pop()
                members.append(member["name"] + " (" + capabilities(member) + ")")
                pending.extend(children.get(member["id"], ()))
            team = ". Team includes " + ", ".join(members) if members else ""
            return f"{lead['name']} — {capabilities(lead)}: {lead['instructions'][:300]}{team}"

        def deliver(agent, task, earlier):
            reports = children.get(agent["id"], [])
            results = []
            if reports:
                required = agent["id"] == root["id"] or run["target"] != "auto"
                guidance = ("Choose at least one direct report." if required else
                            "Return an empty assignments list if you can complete the assignment yourself.")
                roster = "\n".join(branch_description(report) for report in reports)
                work = self.plan(key, agent, reports,
                    f"Direct reports:\n{roster}\nChoose the direct reports whose skills or teams "
                    f"fit the work. {guidance} Return JSON assignments in execution order. Set independent to true "
                    "only for tasks with separate deliverables that need no sibling output.", required,
                    [*material, "Your responsibility:\n"+task, "Earlier work:\n"+handoff(earlier)])
                def independent_leaf(item):
                    member, _, separate = item
                    return separate and not children.get(member["id"]) and member["kind"] != "review"
                for parallel, group in groupby(work, key=independent_leaf):
                    batch = list(group)
                    if parallel and len(batch) > 1:
                        previous = earlier + results
                        with ThreadPoolExecutor(max_workers=2) as pool:
                            futures = [(a,pool.submit(deliver,a,job,previous)) for a,job,_ in batch]
                            try:
                                results.extend((a["name"],future.result()) for a,future in futures)
                            except Exception:
                                if key in self.active:
                                    self.active[key].cancel()
                                for _,future in futures:
                                    future.cancel()
                                raise
                    else:
                        for member, job, _ in batch:
                            results.append((member["name"],deliver(member,job,earlier + results)))
            checks = self.store.rows("SELECT name,check_result FROM artifacts WHERE run_id=?", (key,))
            evidence = f"\n\nFile checks: {json.dumps(checks)}. No generated programs or tests have run."
            if agent["id"] == root["id"]:
                if browser_qa.entrypoint([f["name"] for f in checks]):
                    return self.step(key,agent,"Final review","Review the evidence and deliver the result.",
                        "Summarize the submitted web project briefly. Browser acceptance testing is next.",
                        references=[brief,evidence],fresh=True)
                return self.step(key, agent, "Final review", "Review the evidence and deliver the result.",
                    "Give the actual deliverable, mention any gaps, and keep the final answer concise."
                    + (file_format if file_requested else ""), references=[*material,"Direct reports' outputs:\n"+handoff(results),evidence],
                    collect=collect)
            supervisor = by_id[agent["reports_to"]]["name"]
            prompt = f"Your assignment from {supervisor}:\n{task}"
            references = [*material, "Earlier work:\n"+handoff(earlier), evidence]
            if results:
                references.append("Your direct reports' outputs:\n"+handoff(results))
                prompt += "\nReview and integrate their work."
            prompt += f"\nReturn your deliverable to {supervisor}." + (
                file_format if collect else " Answer inline using Markdown. Fence any code examples with their language.")
            return self.step(key, agent, "Team report" if results else "Assignment", task, prompt,
                             references=references, collect=collect)

        final = deliver(root, "Coordinate the mission described in the brief.", [])
        def inspect():
            files = self.store.rows("SELECT * FROM artifacts WHERE run_id=?", (key,))
            for name,content,imports in sibling_import_repairs(files):
                with self.store.db() as db:
                    db.execute("UPDATE artifacts SET content=? WHERE run_id=? AND name=? AND EXISTS "
                               "(SELECT 1 FROM runs WHERE id=? AND status='running')",(content,key,name,key))
                self.notice(key,"info",f"Repaired {name} using project exports: "+", ".join(imports))
                next(f for f in files if f["name"]==name)["content"] = content
            names = {f["name"].casefold() for f in files}
            missing = [n for n in run["expected"] if n.casefold() not in names]
            return files, missing, inspect_files(files)
        files, missing, issues = inspect()
        repairs = [(n, f"Supply the missing file {n}.") for n in missing]
        for f in files:
            problems = [issue for issue in issues if issue.startswith((f["name"]+":", f["name"]+" imports "))]
            if problems:
                repairs.append((f["name"], "Repair this file. " + " ".join(problems)))
        if file_requested and not files and not missing:
            repairs.append((None,"Supply the requested deliverable as named files."))
        for path, task in repairs:
            current_files = self.store.rows("SELECT name,content FROM artifacts WHERE run_id=?", (key,))
            owner = next((f.get("author_id") for f in files if f["name"] == path),None)
            builder = by_id.get(owner) or by_id.get(run["target"]) or root
            self.step(key, builder, "File repair", task, task + file_format,
                      references=[*material, final, *(f["name"]+"\n"+f["content"] for f in current_files)],
                      collect=True, repair=path)
        files, missing, issues = inspect()
        issues.extend("Missing required file: "+name for name in missing)
        if file_requested and not files:
            issues.append("The mission requested files but produced no exportable files.")
        project = {f["name"]:f["content"] for f in files}
        entry = browser_qa.entrypoint(project)
        verdict = "untested" if files else "none"
        summary = ""
        web_request = (run["qa_config"].get("suites") or run["qa_config"].get("cases") or
                       (entry or browser_qa.entrypoint(run["expected"])) and
                       (re.search(r"<(?:script|form|button|input)\b",project.get(entry,""),re.I) or
                        re.search(r"\b(?:app|application|interactive|calculator)\b",brief,re.I)))
        if web_request and (not entry or issues):
            verdict = "failed"
            summary = "Browser verification blocked by incomplete project files. " + " ".join(issues)
        elif web_request:
            verdict, summary = browser_qa.verify_project(self,run,project,entry)
            final = f"## Browser verification\n\n{summary}\n\nDownload the tested project under Generated files." if verdict=="passed" else summary
        with self.store.db() as db:
            db.execute("UPDATE runs SET inspection=?,verification=? WHERE id=? AND status='running'",
                       (json.dumps(issues), verdict, key))
        if summary and verdict != "passed":
            raise ValueError(summary)
        return final

    def pull(self, data):
        name = model_tag(field(data, "model", 160).lower())
        key = uid()
        with self.store.db() as db:
            try:
                db.execute("INSERT INTO pulls(id,model,status,detail,created) VALUES(?,?,'queued','Waiting for Ollama',?)",
                           (key, name, now()))
            except sqlite3.IntegrityError:
                existing = db.execute("SELECT id FROM pulls WHERE model=? AND status IN ('queued','running')", (name,)).fetchone()
                if not existing:
                    raise
                return {"id": existing[0]}
        threading.Thread(target=self.download, args=(key, name), daemon=True, name="model-pull").start()
        return {"id": key}

    def download(self, key, name):
        previous = 0
        try:
            for event in self.ollama.pull(name):
                detail = event.get("status", "Downloading")
                if detail == "success":
                    if name not in self.available():
                        raise ValueError("Ollama finished the pull, but this tag is unavailable for local chat.")
                    with self.store.db() as db:
                        db.execute("UPDATE pulls SET status='completed',detail='Installed',completed=0,total=0 WHERE id=?", (key,))
                    return
                if time.monotonic() - previous >= 0.3:
                    with self.store.db() as db:
                        db.execute("UPDATE pulls SET status='running',detail=?,completed=?,total=? WHERE id=?",
                                   (detail, event.get("completed", 0), event.get("total", 0), key))
                    previous = time.monotonic()
            raise ValueError("Ollama closed the download early. Pull again to resume.")
        except Exception as exc:
            with self.store.db() as db:
                db.execute("UPDATE pulls SET status='failed',detail=? WHERE id=?", (str(exc), key))
