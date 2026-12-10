# Robric · Local AI Workforce

Rubric turns a brief into a local team mission. Atlas delegates to specialists, each specialist works with the earlier findings, and Atlas reviews the result. Add agents, assign different Ollama models and inspect the complete execution timeline in the browser.

## Start on Windows

1. Install Python 3.10 or later and Ollama, then open Ollama. If the daemon is stopped, start it with `ollama serve`.
2. Double-click **Start Apollo.cmd** in this folder, or run the command below in PowerShell. Keep the service running while using the dashboard.

```powershell
python app.py --open
```

The dashboard is at [127.0.0.1:8765](http://127.0.0.1:8765/). To start without opening a browser, use `python app.py`. To stop the foreground service, press Ctrl+C in its terminal. Python and Ollama run the workforce. Install Playwright and a Chromium browser for agent-run web app tests, as described below.

If the default port is busy, choose another with `python app.py --port 8770 --open`. Use `--ollama-port` for an Ollama daemon on a different local port. Use `--data-dir "D:\Apollo Data"` to choose the workspace location.

## Try a mission

1. Open **Model library**. Installed local chat models appear automatically. To install an additional model, choose **Pull model**, enter an Ollama tag such as `qwen3:1.7b`, and wait for **Installed**. The download needs registry access. Subsequent missions use the installed weights offline.
2. Open **Agents** and choose **Add agent**. Give the specialist a name, role and instructions. Select installed weights or choose **Pull a new model…** to download a tag and assign it in one operation. Keep the editor open to finish saving the agent. The menu on each card lets you edit its definition. The manager can share a model with every specialist.
3. Choose **New mission**. Leave delegation on **Automatic** or select one specialist. For a coding example, ask “Create sum_two.py with an add function and test_sum_two.py with two unittest cases. Return both named files.”
4. Watch the report for the delegation plan, specialist outputs, final answer and generated files. Reopen the report from **Missions** after a refresh or restart. **Run again** starts a new mission with the current roster.

The starter team includes Atlas (manager), Scout (research), Forge (development) and Sage (review). On first launch the service prefers the prototype’s `qwen3:1.7b` tag. When another local chat model is the only available option, Apollo can use it for the starter team. The manager selects the specialists needed for each brief.

## Agent skills and mission reports

Open **Skills → New skill** to write instructions or import a UTF-8 `SKILL.md`. Use a lowercase ID such as `course-design`. A heading names the skill in the library. Optional `name` and `description` front matter is supported. In **Agents**, edit a team member and select their **Assigned skills**. A skill can serve several agents. Each starter role comes with an editable skill.

Apollo stores the editable files in `data/skills/<id>/SKILL.md` (under the chosen data directory). A mission saves each participating agent’s assigned documents at launch. The agent receives those instructions on its model calls. Edit a skill and use **Run again** to try the new version. If the full instructions exceed the model’s context, shorten the assignment or select a larger context.

Open **Missions → Mission report** for formatted answers and individual step outputs. Code blocks have a language label, **Copy** and **Wrap**. The Markdown parser and code highlighting are bundled locally.

## Mission inputs and recovery

Briefs allow 64,000 characters. Attach up to 16 UTF-8 text or code sources totaling 128,000 characters. The optional HTTPS field imports a public page when you launch the mission. Reruns reuse the saved copy. Select **Text only** for prose, or **Downloadable files** when a ZIP is required.

Missions wait when Ollama is offline or has no local chat models. If an agent?s configured model is unavailable, its mission uses the manager?s available model or the smallest available local model. The timeline and notices show the model used. After a restart, Apollo resumes active missions from saved steps. Cancellation disconnects an active inference request.

Two missions can run concurrently by default. Within a mission, two independent leaf assignments can overlap when the planner marks them independent. Dependent assignments and reviewers receive the preceding outputs in order. Use `--workers 1` to limit the number of active missions, `--call-timeout 180` to set the inference deadline, or `--context 16384` to request a larger context on a model that supports it. Long inputs are summarized in chunks and the report retains the originals.

## Reporting lines

In **Workforce topology**, click **+** beside an agent to add a direct report. Click an existing agent’s name to change **Reports to**. Any specialist can lead a team. Existing agents start under Atlas. Moving a lead moves its branch, and removing a lead moves its direct reports up one level.

For example, if Nova reports to Forge, a mission pinned to Nova follows **Atlas → Forge → Nova**. Nova returns its work to Forge, and Forge reviews it for Atlas. The mission report retains the reporting lines from the time you launched the mission.

## Files and verification

For coding missions, select **Downloadable files** and list the required paths. Apollo checks the ZIP for missing files, Python syntax errors, unresolved names and missing imports. A repair step attempts to fix detected issues. The report shows conflicts and outstanding issues. **Files untested** means the code still needs execution evidence. Review the exported code before running its tests. The command in the mission report executes generated Python with your Windows account’s permissions and records the process output.

```powershell
python verify_mission.py MISSION_ID
python verify_mission.py MISSION_ID --entry main.py --timeout 30
```

Replace `MISSION_ID` with the report’s full ID and `main.py` with a generated entry point. If the service uses a custom data directory, pass the same `--data-dir` to the verifier. Each attempt appends evidence and updates the verification badge. Exit codes are 0 for passing checks, 1 for a failed check, 2 for invalid input, and 3 for incomplete verification such as zero discovered tests. Tests use closed standard input and a timeout per process.

### Agent-run browser verification

For an interactive HTML deliverable, Apollo's reviewer runs functional checks in a fresh local Chromium browser. Install the browser testing dependency once with `python -m pip install playwright`. Apollo can use installed Chrome or Edge. If neither is available, install Chromium once with `python -m playwright install chromium`. The tests run offline after installation.

The reviewer creates a fixed set of browser interactions and expected results. **Run again** can reuse the previous run's acceptance checks for the same brief. A failed check sends the observed output and the builder's current files back to the agent that produced them. **Browser repair model** allows the same builder to use a different installed model for this work. Apollo reruns the checks after every repair and records the build fingerprint and results in **Mission report**. A missing runtime, invalid test plan or exhausted repair budget cannot produce a passing verdict.

## Architecture

Read the [application architecture](docs/architecture.html) directly or open **Architecture** in the sidebar. It covers the component diagram, mission sequence, module boundaries, storage schema, HTTP API, offline behavior, failure recovery and the proposed Windows WebView host.

- `app.py` serves the browser and JSON API on loopback.
- `workforce/engine.py` manages agents, concurrent missions, saved checkpoints and background model pulls.
- `workforce/ollama.py` handles Ollama’s local inventory, model metadata, chat and download protocols.
- `workforce/store.py` owns SQLite transactions, seed records and restart recovery.
- `web/` contains all dashboard assets. The application needs no frontend build step.
- `data/` holds local application state. Stop the service and copy this directory to back up your work. Model weights live in Ollama’s own storage.

## Check the application

```powershell
python -m unittest discover -s tests -v
node --test tests/test_report.cjs
```

The suite starts an isolated application and a loopback Ollama protocol fixture. It covers dynamic agents, saved roster snapshots, multi-agent handoffs, generated ZIP contents, real Python test execution, pull progress and failures, offline runtime handling, cancellation and restart recovery. It uses temporary databases and small local fixtures.
