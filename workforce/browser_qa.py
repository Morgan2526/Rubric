"""Run functional UI checks against an in-memory copy of one generated web project."""
import hashlib
import json
import mimetypes
import os
import re
import shutil
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from .ollama import Stopped

ORIGIN = "http://apollo-qa.invalid"
MAX_REPAIRS = 8


def digest(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def entrypoint(files):
    pages = [p for p in files if p.lower().endswith((".html", ".htm")) and not Path(p).name.startswith("test_")]
    return next((p for p in sorted(pages, key=lambda p: (p.count("/"), p))
                 if Path(p).name.lower() == "index.html"), pages[0] if pages else None)


def browser_path():
    for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if os.environ.get(env):
            for sub in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe"):
                path = Path(os.environ[env]) / sub
                if path.is_file():
                    return str(path)
    return next((p for n in ("chromium", "google-chrome", "microsoft-edge") if (p := shutil.which(n))), None)


def validate_cases(plan):
    cases = plan.get("cases") if isinstance(plan, dict) else None
    if not isinstance(cases, list) or not 3 <= len(cases) <= 16:
        raise ValueError("Provide 3 to 16 different functional cases.")
    names, sequences = set(), set()
    for c in cases:
        if (not isinstance(c, dict) or not all(isinstance(c.get(k), str) and 0 < len(c[k]) <= 240
                                               for k in ("name","result"))
                or not isinstance(c.get("expected"),str) or len(c["expected"])>240):
            raise ValueError("Each case needs a name, result CSS selector and exact expected display value.")
        actions = c.get("actions")
        if not isinstance(actions, list) or not 1 <= len(actions) <= 32:
            raise ValueError("Each case needs at least one interaction.")
        for a in actions:
            if not isinstance(a, dict) or a.get("action") not in ("click", "fill", "key"):
                raise ValueError("Use only click, fill or key interactions.")
            if not all(isinstance(a.get(k, ""), str) and len(a.get(k, "")) <= 240 for k in ("target","value")):
                raise ValueError("Invalid action target or value.")
            if not (a.get("value") if a["action"] == "key" else a.get("target")):
                raise ValueError("Missing action target or key.")
        names.add(c["name"])
        sequences.add(json.dumps(actions, sort_keys=True))
    if len(names) != len(cases) or len(sequences) != len(cases):
        raise ValueError("Cases must exercise distinct behaviors.")
    return cases


def test_browser(files, entry, plan, control=None):
    def alive():
        if control and control.cancelled.is_set():
            raise Stopped()
    try:
        from playwright.sync_api import sync_playwright, expect, Error as BrowserError
    except ImportError:
        return "skipped", ["Install browser QA with python -m pip install playwright."]
    results = []
    errors = []
    console = []
    def route_request(route):
        url = urlsplit(route.request.url)
        name = unquote(url.path.lstrip("/"))
        if url.scheme != "http" or url.netloc != "apollo-qa.invalid" or route.request.method != "GET":
            route.abort()
            return
        content = assets.get(name)
        if content is None:
            route.fulfill(status=404, body="Missing generated file")
            return
        mime = mimetypes.guess_type(name)[0] or "text/plain"
        policy = ("default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                  "img-src 'self' data:; font-src 'self'; frame-src 'self'; connect-src 'self'; "
                  "form-action 'none'; object-src 'none'; base-uri 'none'")
        route.fulfill(status=200, headers={"Content-Type": mime+"; charset=utf-8",
                                          "Content-Security-Policy":policy}, body=content.encode())
    assets = dict(files)
    suites = plan.get("suites", {})
    assets.update(suites)
    alive()
    try:
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(executable_path=browser_path(), chromium_sandbox=True,
                    args=["--disable-background-networking", "--disable-sync", "--no-first-run",
                          "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"])
            except BrowserError as exc:
                return "skipped", ["Browser could not start. Install Chrome or Edge, or run playwright install chromium.", str(exc)[:700]]
            with browser:
                def open_page(path):
                    ctx = browser.new_context(accept_downloads=False, service_workers="block")
                    ctx.route("**/*", route_request)
                    ctx.route_web_socket("**/*", lambda ws: ws.close())
                    page = ctx.new_page()
                    page.set_default_timeout(1800)
                    page.on("pageerror", lambda err: errors.append(str(err)[:250]))
                    def console_error(message):
                        if message.type=="error" and len(console)<8 and message.text not in console:
                            console.append(message.text[:450])
                    page.on("console",console_error)
                    page.on("dialog", lambda dlg: dlg.dismiss())
                    page.goto(ORIGIN+"/"+quote(path), wait_until="load", timeout=8000)
                    return ctx,page
                for name in suites:
                    alive()
                    ctx,page = open_page(name)
                    try:
                        page.wait_for_function("document.querySelector('#summary')?.textContent.includes('checks passed')",timeout=12000)
                        rows = page.locator("#results li").evaluate_all(
                            "(rows)=>rows.map(r=>[r.dataset.ok,r.textContent.slice(0,400)])")
                        summary = page.locator("#summary").inner_text()
                        count = re.fullmatch(r"(\d+) of (\d+) checks passed\. (\d+) failed\.", summary.strip())
                        passed_rows = sum(flag=="true" for flag,_ in rows)
                        counts = (passed_rows,len(rows),len(rows)-passed_rows)
                        if (not rows or not count or tuple(map(int,count.groups())) != counts
                                or any(r[0] not in ("true","false") for r in rows)):
                            results.append("FAIL: incomplete results from "+name)
                        else:
                            results.extend(("PASS: " if flag=="true" else "FAIL: ")+label for flag,label in rows)
                    finally:
                        ctx.close()
                for case in plan.get("cases", []):
                    alive()
                    ctx,page = open_page(entry)
                    try:
                        for action in case["actions"]:
                            alive()
                            kind = action["action"]
                            if kind=="key":
                                page.keyboard.press(action["value"])
                            else:
                                target = page.locator(action["target"])
                                if kind=="click": target.click()
                                else: target.fill(action.get("value",""))
                        output = page.locator(case["result"])
                        is_field = output.evaluate("e=>['INPUT','TEXTAREA','SELECT'].includes(e.tagName)")
                        assertion = expect(output).to_have_value if is_field else expect(output).to_have_text
                        try:
                            assertion(case["expected"],timeout=1800)
                        except AssertionError:
                            actual = output.evaluate("(e)=>String(e.value ?? e.textContent).trim()")
                            raise ValueError(f"expected {case['expected']!r}, observed {actual!r}") from None
                        results.append("PASS: "+case["name"])
                    except (BrowserError, ValueError) as exc:
                        results.append("FAIL: "+case["name"]+" — "+str(exc)[:380])
                    finally:
                        ctx.close()
    except BrowserError as exc:
        results.append("FAIL: browser execution — "+str(exc)[:500])
    results.extend("FAIL: page error — "+e for e in dict.fromkeys(errors))
    if console:
        for index,line in enumerate(results):
            if line.startswith("FAIL:"):
                results[index] += "\nBrowser console: "+" | ".join(console)
                break
    if not results:
        return "skipped", ["No runnable browser checks were supplied."]
    return ("failed" if any(r.startswith("FAIL:") for r in results) else "passed"), results


def repair_blocks(answer, blocks, owned, db, key, issues):
    """Accept only the author's project files. No edits to independent tests."""
    allowed = set(owned)
    if len(owned)==1 and owned[0].lower().endswith((".html",".htm")):
        script = re.fullmatch(r"\s*\x60{3}(?:js|javascript)[ \t]*\n(.*?)\n\x60{3}\s*", answer, re.S|re.I)
        if script:
            html = db.execute("SELECT content FROM artifacts WHERE run_id=? AND name=?", (key,owned[0])).fetchone()[0]
            spans = list(re.finditer(r"(<script\s*>)(.*?)(</script\s*>)",html,re.I|re.S))
            if len(spans)==1:
                m = spans[0]
                issues.clear()
                return [(owned[0],html[:m.start(2)]+"\n"+script[1]+"\n"+html[m.end(2):],"Source file")]
    cleaned = [b for b in blocks if b[0] in allowed]
    if cleaned:
        return cleaned
    # Models sometimes omit the filename when fixing exactly one file.
    if len(owned) == 1:
        name = owned[0]
        single = re.fullmatch(r"\s*\x60{3}(?:html|css|javascript|js)?[ \t]*\n(.*?)\n\x60{3}\s*", answer, re.S|re.I)
        raw = single[1] if single else answer.strip()
        if name.lower().endswith(".html") and re.match(r"(?:<!doctype\s+html|<html\b)", raw, re.I) and raw.lower().endswith("</html>"):
            issues.clear()
            return [(name,raw+"\n","Source file")]
    # A targeted replacement avoids rewriting the working parts of larger files.
    raw = re.sub(r"^\s*\x60{3}json\s*|\s*\x60{3}\s*$", "", answer.strip())
    try:
        edits = json.loads(raw)["edits"]
        if not isinstance(edits,list) or not 1 <= len(edits) <= 16:
            raise ValueError()
        updated = {}
        for edit in edits:
            name,old,new = (edit[k] for k in ("file","old","new"))
            if name not in allowed or not isinstance(old,str) or not old or not isinstance(new,str):
                raise ValueError()
            if name not in updated:
                updated[name] = db.execute("SELECT content FROM artifacts WHERE run_id=? AND name=?", (key,name)).fetchone()[0]
            if updated[name].count(old) != 1:
                raise ValueError()
            updated[name] = updated[name].replace(old,new,1)
        issues.clear()
        return [(n,s,"Source file") for n,s in updated.items()]
    except (ValueError,KeyError,TypeError):
        issues.append("Browser repair produced no applicable changes to the builder's files.")
        return []


CASE_SCHEMA = {
    "type":"object", "required":["cases"], "properties":{"cases":{
        "type":"array","minItems":3,"maxItems":16,"items":{
            "type":"object","required":["name","actions","result","expected"],"properties":{
                "name":{"type":"string"},"result":{"type":"string"},"expected":{"type":"string"},
                "actions":{"type":"array","minItems":1,"maxItems":32,"items":{
                    "type":"object","required":["action","target","value"],"properties":{
                        "action":{"type":"string","enum":["click","fill","key"]},
                        "target":{"type":"string"},"value":{"type":"string"}}}}}}}}}


def verify_project(engine, run, files, entry):
    from .store import now
    key, config = run["id"],run["qa_config"]
    members = {a["id"]:a for a in run["crew"]}
    reviewer = config.get("reviewer") or next((a for a in members.values() if a["kind"]=="review"),run["crew"][0])
    get_files = lambda: {r["name"]:r["content"] for r in engine.store.rows(
        "SELECT name,content FROM artifacts WHERE run_id=?", (key,))}
    plan = {k:config[k] for k in ("suites","cases") if config.get(k)}
    if not plan:
        prompt = ("Create independent browser acceptance tests for the user's requested behavior. "
                  "Use the actual selectors and button text in the supplied files. Each case starts on a fresh page. "
                  "Specify click or fill with a Playwright CSS locator, or key with a keyboard key. For clicks value is empty. "
                  "Use a result selector and the exact final displayed text or input value. Cover normal and edge behavior. "
                  "Derive expected values from the request independently of the implementation.")
        for attempt in range(2):
            answer = engine.step(key, reviewer, "Browser test plan", f"Design functional checks (attempt {attempt+1}).",
                                 prompt, CASE_SCHEMA, [run["brief"],files[entry]],fresh=True)
            try:
                plan = {"cases":validate_cases(json.loads(answer))}
                break
            except (ValueError, TypeError) as exc:
                prompt += "\nCorrect the invalid test plan: "+str(exc)
        if not plan:
            return "skipped","The reviewer could not produce a runnable independent test plan."
        config.update(plan)
        with engine.store.db() as db:
            db.execute("UPDATE runs SET qa_config=? WHERE id=? AND status='running'",(json.dumps(config),key))

    previous_failures = None
    for iteration in range(1,MAX_REPAIRS+2):
        label = f"{reviewer['name']} · Browser QA {iteration}"
        saved = engine.store.rows("SELECT status,output FROM checks WHERE run_id=? AND label=?", (key,label))
        files = get_files()
        fingerprint = digest(files)
        if saved:
            status = saved[0]["status"]
            proof = json.loads(saved[0]["output"])
            lines = proof["results"]
            if status=="passed" and proof["build_sha256"] != fingerprint:
                raise ValueError("The project changed after its recorded browser verification.")
        else:
            status,lines = test_browser(files,entry,plan,engine.active.get(key))
            proof = {"build_sha256":fingerprint,"suite_sha256":digest(plan),"results":lines}
            output = json.dumps(proof,ensure_ascii=False,indent=2)
            stamp = now()
            with engine.store.db() as db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT status FROM runs WHERE id=?",(key,)).fetchone()[0] != "running":
                    raise Stopped()
                db.execute("INSERT INTO checks(run_id,label,status,output,created) VALUES(?,?,?,?,?)",
                           (key,label,status,output,stamp))
                db.execute("""INSERT INTO steps(run_id,agent,model,stage,assignment,output,status,started,finished)
                    VALUES(?,?,?,?,?,?,?,?,?)""",(key,reviewer["name"],"Local Chromium","Browser QA",
                    f"Execute the frozen acceptance tests, round {iteration}.","\n".join("- "+l for l in lines),status,stamp,stamp))
                db.execute("UPDATE runs SET verification=? WHERE id=?",(status,key))
        passed = sum(line.startswith("PASS:") for line in lines)
        summary = f"{reviewer['name']} ran {len(lines)} browser checks on build {proof['build_sha256'][:12]}. {passed} passed."
        if status == "passed":
            return status,summary
        if status == "skipped":
            return status,"Browser verification incomplete. "+" ".join(lines)
        if iteration > MAX_REPAIRS:
            return status,summary+" The repair limit was reached. See the final browser log."
        owners = {}
        for item in engine.store.rows("SELECT name,author_id FROM artifacts WHERE run_id=? ORDER BY name",(key,)):
            if item["name"].lower().endswith((".html",".htm",".css",".js",".mjs")) and not Path(item["name"]).name.startswith("test_"):
                if item["author_id"] not in members:
                    return "failed",summary+f" No recorded builder for {item['name']}."
                owners.setdefault(item["author_id"],[]).append(item["name"])
        if not owners:
            return "failed",summary+" No editable browser files have a recorded builder."
        failed = [l for l in lines if l.startswith("FAIL:")]
        stagnant = previous_failures == failed
        previous_failures = failed
        for owner,paths in owners.items():
            builder = members[owner].copy()
            if config.get("repair_model"):
                builder["model"] = config["repair_model"]
            task = f"Fix browser failures from {reviewer['name']}, round {iteration}. Owned files: {', '.join(paths)}."
            if saved and engine.store.rows("SELECT 1 FROM steps WHERE run_id=? AND agent=? AND stage='Browser repair' "
                    "AND assignment=? AND status='completed'",(key,builder["name"],task)):
                continue
            prompt = (task+"\nImplement the corrections yourself. All prior passing checks must still pass. "
                      "Return the full corrected files, each with its filename as a heading and language fenced code, "
                      "or return JSON edits with file, old and new strings, each old string matching exactly once. "
                      "Keep implementation compact. External resources and eval are unavailable. Do not modify tests. "
                      "The test names, inputs, expected values and observed failures follow.\n"+"\n".join(failed))
            # Send the original assertions and locator aliases that explain failures,
            # without making a small local model reread the entire test harness.
            specs = []
            for suite in plan.get("suites",{}).values():
                source = suite.splitlines()
                titles = [line.split(" — ",1)[-1].split(" (",1)[0] for line in failed]
                indices = set()
                for i,line in enumerate(source):
                    if any(title in line for title in titles) or "aliases" in line or "querySelector(" in line:
                        indices.update(range(i,min(i+3,len(source))))
                specs.append("\n".join(source[i] for i in sorted(indices)) or suite)
            if not specs:
                specs.append(json.dumps(plan.get("cases",[])))
            prompt += ("\nWhen only behavior is broken in a page with one inline script, you may reply with "
                       "one javascript fence containing the complete replacement script and no other text. "
                       "Use a full HTML file if the markup also needs changes. Preserve working interactions.")
            # Put the repair task after the source as well. Some small models otherwise
            # complete the last file they read instead of implementing the failed behavior.
            rebuild = stagnant and len(failed)*2 >= len(lines)
            if stagnant:
                diagnosis = engine.step(key,reviewer,"Failure diagnosis",
                    f"Diagnose repeated browser failures before repair {iteration}.",
                    "As the tester, explain the root causes and the smallest changes the builder must make. "
                    "Give concrete implementation requirements using the observed failing actions. Do not write code.",
                    references=[run["brief"],*failed,*(files[p] for p in paths),
                                "Report the causes and required changes now."],fresh=True)
            else:
                diagnosis = ""
            refs = [run["brief"],"Frozen acceptance tests:\n"+"\n".join(specs)]
            if not rebuild:
                refs.extend(f"Current {p}:\n{files[p]}" for p in paths)
            direction = ("Reimplement your owned files from the requested behavior. Your last two builds failed "
                         "the same acceptance checks. Supply a complete working replacement."
                         if rebuild else "Edit the implementation to resolve these specific failures.")
            refs.append(f"{reviewer['name']}'s feedback:\n"+diagnosis+"\n"+"\n".join(failed)+
                        "\n"+direction+" Return only your corrected source or exact edits for "+", ".join(paths)+".")
            engine.step(key,builder,"Browser repair",task,prompt,references=refs,collect=True,repair=paths,fresh=True)

