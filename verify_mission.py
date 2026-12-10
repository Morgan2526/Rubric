"""Run reviewed mission files under the current user's account and save the evidence."""
import argparse
from contextlib import closing
import os
import re
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from workforce.store import now
from workforce.artifacts import filename

ROOT = Path(__file__).resolve().parent


def run_check(args, workspace, timeout):
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    try:
        result = subprocess.run([sys.executable, *args], cwd=workspace, timeout=timeout,
                                stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace", env=env)
        output = result.stdout + result.stderr
        status = "passed" if result.returncode == 0 else "failed"
        if status == "passed" and args[:2] == ["-m", "unittest"]:
            counts = re.findall(r"^Ran (\d+) tests? in ", result.stderr, re.M)
            skip = re.search(r"^OK \(.*?skipped=(\d+)", result.stderr, re.M)
            if not counts or not int(counts[-1]) or (skip and int(skip[1]) > 0):
                status = "skipped"
        return status, output[-16000:] or f"Process exited with code {result.returncode}."
    except subprocess.TimeoutExpired:
        return "failed", f"Python exceeded the {timeout}-second timeout."


def verify(db_path, mission, entry, timeout):
    if not db_path.is_file():
        raise ValueError("Workspace database not found.")
    with closing(sqlite3.connect(db_path)) as db, db:
        saved = db.execute("SELECT status FROM runs WHERE id=?", (mission,)).fetchone()
        if saved is None or saved[0] in ("queued", "running", "waiting"):
            raise ValueError("Choose a finished mission.")
        files = db.execute("SELECT name,content FROM artifacts WHERE run_id=?", (mission,)).fetchall()
        if not files:
            raise ValueError("This mission has no generated files.")
        with tempfile.TemporaryDirectory(prefix="apollo-review-") as work:
            root = Path(work).resolve()
            for name, content in files:
                target = (root / name).resolve()
                if not filename(name) or not target.is_relative_to(root) or target == root:
                    raise ValueError("Invalid generated file path.")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
            outcomes = []
            if entry:
                if entry not in dict(files) or not entry.lower().endswith(".py"):
                    raise ValueError("Use the exact name of a Python file from the mission report.")
                outcomes.append(("Run " + entry, *run_check([str(root / entry)], root, timeout)))
            test_dirs = sorted({str(p.parent.relative_to(root)) for p in root.rglob("test*.py")})
            if not test_dirs:
                outcomes.append(("Unit tests", "skipped", "No test*.py files found in the generated project."))
            else:
                # Run exact files to avoid discovering a nested package a second time.
                for folder in test_dirs:
                    for test in sorted((root / folder).glob("test*.py")):
                        label = test.relative_to(root).as_posix()
                        outcomes.append(("Unit tests · " + label, *run_check(
                            ["-m", "unittest", "discover", "-s", folder, "-p", test.name, "-v"], root, timeout)))
            for label, status, output in outcomes:
                db.execute("INSERT INTO checks(run_id,label,status,output,created) VALUES(?,?,?,?,?)",
                           (mission, label, status, output, now()))
                print(f"{label}: {status}\n{output}")
            statuses = {status for _, status, _ in outcomes}
            verdict = "failed" if "failed" in statuses else "skipped" if "skipped" in statuses else "passed"
            if "verification" in {row[1] for row in db.execute("PRAGMA table_info(runs)")}:
                db.execute("UPDATE runs SET verification=? WHERE id=?", (verdict,mission))
    return {"passed":0,"failed":1,"skipped":3}[verdict]


def main():
    parser = argparse.ArgumentParser(description="Execute reviewed generated Python on this machine and record the results in Apollo.")
    parser.add_argument("mission", help="Mission ID from the report")
    parser.add_argument("--entry", help="Optional Python entry point, e.g. main.py")
    parser.add_argument("--timeout", type=int, default=30, help="Maximum seconds per Python process")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error("Choose a timeout of at least one second.")
    try:
        return verify(args.data_dir / "workforce.sqlite3", args.mission, args.entry, args.timeout)
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(2, f"{exc}\n")


if __name__ == "__main__":
    sys.exit(main())
