"""Apollo Workforce's local HTTP entry point. Run with python app.py."""
import argparse
import io
import json
import mimetypes
import re
import sqlite3
import sys
import traceback
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit

from workforce.engine import Engine
from workforce.ollama import Ollama, RuntimeUnavailable
from workforce.store import Store
from workforce.skills import SkillConflict
from workforce.sources import read_url


ROOT = Path(__file__).resolve().parent
STATIC = {"/": "web/index.html", "/style.css": "web/style.css", "/app.js": "web/app.js",
          "/vendor/marked.js": "web/vendor/marked/marked.umd.js", "/report.js": "web/report.js",
          "/art.js": "web/art.js", "/mark.svg": "web/mark.svg", "/architecture.html": "docs/architecture.html"}


class Handler(BaseHTTPRequestHandler):
    def send(self, status, body, kind="application/json", filename=None):
        if kind == "application/json":
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        if self.headers.get_content_type() != "application/json":
            raise ValueError("Send this request as JSON.")
        length = int(self.headers.get("Content-Length", 0))
        path = urlsplit(self.path).path
        limit = 3 * 1024 * 1024 if path == "/api/missions" else 65536
        if path == "/api/skills" or path.startswith("/api/skills/"):
            limit = 512 * 1024
        if not 0 < length <= limit:
            raise ValueError("Invalid request length.")
        data = json.loads(self.rfile.read(length))
        if not isinstance(data, dict):
            raise ValueError("Expected a JSON object.")
        return data

    def dispatch(self):
        host = self.headers.get("Host", "")
        port = self.server.server_port
        if host not in {f"localhost:{port}", f"127.0.0.1:{port}"}:
            return self.send(403, {"error": "Use the workspace's loopback address."})
        if self.command != "GET" and self.headers.get("Origin") not in (None, f"http://{host}"):
            return self.send(403, {"error": "Open the local workspace before making changes."})
        engine = self.server.engine
        store = engine.store
        path = urlsplit(self.path).path
        if self.command == "GET":
            if path in STATIC:
                target = ROOT / STATIC[path]
                kind = mimetypes.guess_type(target)[0] or "application/octet-stream"
                if path.endswith(".js"):
                    kind = "text/javascript"
                return self.send(200, target.read_bytes(), kind + ("; charset=utf-8" if kind.startswith("text/") else ""))
            if path == "/api/workspace":
                try:
                    runtime = {"online": True, "models": engine.ollama.inventory(), "error": ""}
                except (OSError, RuntimeError, ValueError) as exc:
                    runtime = {"online": False, "models": [], "error": str(exc)}
                return self.send(200, {"agents": store.agents(), "skills": store.skills.catalog(),
                    "runs": store.runs(), "runtime": runtime,
                    "pulls": store.rows("SELECT * FROM pulls ORDER BY rowid DESC LIMIT 30")})
            skill = re.fullmatch(r"/api/skills/([a-z0-9-]+)", path)
            if skill:
                return self.send(200, store.skills.read(skill[1]))
            match = re.fullmatch(r"/api/missions/([a-f0-9]{32})(/files.zip)?", path)
            if match:
                key = match[1]
                run = store.run(key)
                if match[2]:
                    if not run["artifacts"]:
                        raise LookupError("This mission has no generated files.")
                    output = io.BytesIO()
                    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
                        for f in store.rows("SELECT name,content FROM artifacts WHERE run_id=?", (key,)):
                            archive.writestr(f["name"], f["content"])
                    return self.send(200, output.getvalue(), "application/zip", "apollo-" + key[:8] + ".zip")
                return self.send(200, run)
        else:
            data = self.body()
            if self.command == "POST":
                if path == "/api/skills":
                    return self.send(201, store.skills.save(data.get("id"), data.get("markdown"), create=True))
                if path == "/api/sources":
                    try:
                        source = read_url(data.get("url"))
                    except (OSError, HTTPException, UnicodeError, LookupError) as exc:
                        raise ValueError(f"Could not read the source: {exc}") from exc
                    return self.send(200, source)
                operations = {"/api/agents": engine.save_agent, "/api/missions": engine.submit,
                              "/api/pulls": engine.pull}
                if path in operations:
                    return self.send(201 if path == "/api/agents" else 202, operations[path](data))
                cancel = re.fullmatch(r"/api/missions/([a-f0-9]{32})/cancel", path)
                resume = re.fullmatch(r"/api/missions/([a-f0-9]{32})/resume", path)
                if resume:
                    return self.send(202, engine.resume(resume[1]))
                if cancel:
                    engine.cancel(cancel[1])
                    return self.send(200, {"ok": True})
            match = re.fullmatch(r"/api/agents/([a-z0-9]+)", path)
            skill = re.fullmatch(r"/api/skills/([a-z0-9-]+)", path)
            if skill and self.command == "PUT":
                return self.send(200, store.skills.save(skill[1], data.get("markdown"), revision=data.get("revision")))
            if match and self.command == "PUT":
                return self.send(200, engine.save_agent(data, match[1]))
            if match and self.command == "DELETE":
                engine.remove_agent(match[1])
                return self.send(200, {"ok": True})
        raise LookupError("Page or resource not found.")

    def handle_request(self):
        try:
            self.dispatch()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except LookupError as exc:
            self.send(404, {"error": str(exc)})
        except SkillConflict as exc:
            self.send(409, {"error": str(exc)})
        except ValueError as exc:
            self.send(400, {"error": str(exc)})
        except sqlite3.IntegrityError:
            self.send(409, {"error": "An agent already uses that name."})
        except (RuntimeUnavailable, TimeoutError) as exc:
            self.send(503, {"error": str(exc)})
        except Exception:
            traceback.print_exc()
            self.send(500, {"error": "The local service could not complete this request."})

    do_GET = do_POST = do_PUT = do_DELETE = handle_request


def lock_workspace(directory):
    directory.mkdir(parents=True, exist_ok=True)
    lock = (directory / "service.lock").open("a+b")
    try:
        if sys.platform == "win32":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        raise SystemExit("This workspace is already open in another Apollo service.")
    return lock


def main():
    parser = argparse.ArgumentParser(description="Apollo local AI workforce")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true", help="Open the dashboard in the default browser")
    parser.add_argument("--ollama-port", type=int, default=11434)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--workers", type=int, default=2, help="Concurrent missions (1–8)")
    parser.add_argument("--context", type=int, default=8192, help="Maximum context tokens per model call")
    parser.add_argument("--call-timeout", type=int, default=180, help="Deadline in seconds for each Ollama call")
    options = parser.parse_args()
    if not 1 <= options.workers <= 8 or not 2048 <= options.context <= 131072 or options.call_timeout < 1:
        parser.error("Choose 1–8 workers, 2048–131072 context tokens and a positive call timeout.")
    with lock_workspace(options.data_dir), ThreadingHTTPServer(("127.0.0.1", options.port), Handler) as server:
        ollama = Ollama(options.ollama_port,options.context,options.call_timeout)
        default = "qwen3:1.7b"
        try:
            models = ollama.inventory()
            if models and default not in {m["name"] for m in models}:
                default = min(models, key=lambda m: m["size"])["name"]
        except (OSError, RuntimeError, ValueError):
            pass
        engine = Engine(Store(options.data_dir / "workforce.sqlite3", default), ollama,options.workers)
        server.engine = engine
        engine.start()
        print(f"Apollo is ready at http://127.0.0.1:{server.server_port}", flush=True)
        if options.open:
            webbrowser.open(f"http://127.0.0.1:{server.server_port}/")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            engine.stop()


if __name__ == "__main__":
    main()
