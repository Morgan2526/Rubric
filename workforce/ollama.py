"""Ollama adapter for inventory, downloads and inference using local weights."""
import io
import json
import re
import select
import socket
import threading
import time
from http.client import HTTPConnection, HTTPException, HTTPResponse
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class RuntimeUnavailable(RuntimeError):
    pass


class Offline(RuntimeUnavailable):
    """The local service can recover without changing the mission."""


class IncompleteAnswer(ValueError):
    pass


class Stopped(Exception):
    pass


class ChatControl:
    def __init__(self):
        self.cancelled = threading.Event()

    def cancel(self):
        self.cancelled.set()


class ReplyStream(io.RawIOBase):
    """Keep stdlib HTTP framing while making every header/body read interruptible on Windows."""
    def __init__(self, sock, control, deadline):
        self.sock = sock
        self.control = control
        self.deadline = deadline

    def makefile(self, mode):
        return io.BufferedReader(self)

    def readable(self):
        return True

    def readinto(self, buffer):
        while not self.control.cancelled.is_set():
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError()
            ready, _, _ = select.select([self.sock], [], [], min(remaining, 0.15))
            if ready:
                return self.sock.recv_into(buffer)
        raise Stopped()


def model_tag(value):
    if not isinstance(value, str) or len(value) > 160 or not re.fullmatch(
        r"(?:[a-z0-9][a-z0-9_-]*/)?[a-z0-9][a-z0-9._-]*(?::[a-z0-9][a-z0-9._-]*)?", value
    ):
        raise ValueError("Enter an Ollama model tag, for example qwen3:1.7b.")
    if re.search(r"(?:^|[-:])cloud(?:$|[-:])", value):
        raise ValueError("Choose a model with local weights for offline inference.")
    return value if ":" in value else value + ":latest"


class Ollama:
    def __init__(self, port=11434, context=8192, timeout=180):
        self.port = port
        self.context = context
        self.timeout = timeout
        self.base = f"http://127.0.0.1:{port}"
        self.client = build_opener(ProxyHandler({}), NoRedirect())

    def request(self, path, payload=None, timeout=10):
        body = None if payload is None else json.dumps(payload).encode()
        req = Request(self.base + path, data=body, headers={"Content-Type": "application/json"})
        try:
            return self.client.open(req, timeout=timeout)
        except HTTPError as exc:
            detail = exc.read(4096).decode(errors="replace")
            try:
                detail = json.loads(detail).get("error", detail)
            except (ValueError, AttributeError):
                pass
            error = Offline if exc.code in (502, 503, 504) else RuntimeUnavailable
            raise error(f"Ollama returned {exc.code}. {detail}") from exc
        except (URLError, OSError, socket.timeout) as exc:
            raise Offline("Waiting for local Ollama. Open Ollama or run ollama serve.") from exc

    def inventory(self):
        with self.request("/api/tags", timeout=3) as response:
            raw = json.load(response)["models"]
        models = []
        for model in raw:
            try:
                name = model_tag(model["name"])
            except ValueError:
                continue
            if model.get("remote_model") or model.get("remote_host"):
                continue
            capabilities = model.get("capabilities") or []
            if capabilities and "completion" not in capabilities:
                continue
            details = model.get("details") or {}
            models.append(dict(name=name, size=model.get("size", 0), family=details.get("family", ""),
                               parameters=details.get("parameter_size", ""), quantization=details.get("quantization_level", "")))
        return models

    def local_json(self, path, payload, control):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=3)
        deadline = time.monotonic() + self.timeout
        try:
            if control.cancelled.is_set():
                raise Stopped()
            conn.connect()
            conn.sock.settimeout(self.timeout)
            conn.request("POST", path, json.dumps(payload).encode(), {"Content-Type":"application/json"})
            stream = ReplyStream(conn.sock,control,deadline)
            with HTTPResponse(stream, method="POST") as response:
                response.begin()
                if response.status >= 300:
                    detail = response.read(4096).decode(errors="replace")
                    error = Offline if response.status in (404, 502, 503, 504) else RuntimeUnavailable
                    raise error(f"Ollama returned {response.status} for {path}: {detail}")
                return json.load(response)
        except TimeoutError as exc:
            raise TimeoutError(f"Ollama exceeded the {self.timeout}-second call deadline.") from exc
        except (OSError, HTTPException) as exc:
            raise Offline("Ollama disconnected. Waiting to resume this mission.") from exc
        finally:
            conn.close()

    def chat(self, agent, prompt, schema=None, history=(), *, control=None, references=(), on_digest=None,
             source_edit=False):
        control = control or ChatControl()
        name = model_tag(agent["model"])
        metadata = self.local_json("/api/show", {"model": name}, control)
        if metadata.get("remote_model") or metadata.get("remote_host") or not metadata.get("model_info"):
            raise ValueError(f"{name} has no verified local weights. Assign an installed local model.")
        info = metadata["model_info"]
        capacity = info.get(str(info.get("general.architecture")) + ".context_length")
        ctx = min(self.context, capacity) if isinstance(capacity, int) and capacity > 0 else self.context
        system = agent["role"] + "\n" + agent["instructions"]
        skills = agent.get("skills", [])
        if skills:
            system += ("\n\nApply the following assigned skills when relevant to your current task. "
                       "Respect the mission's required output format.\n" +
                       "\n\n".join(f"--- Skill: {s['name']} ---\n{s['markdown']}" for s in skills))
        if not schema:
            system += "\nUse language-labeled fenced code blocks for source code and JSON examples."
        reference = "\n\n".join([*(m["content"] for m in history), *references])
        overhead = 256 + len(system.encode()) + (len(json.dumps(schema).encode()) if schema else 0)
        input_bytes = len(prompt.encode()) + len(reference.encode()) + 4
        # Keep small tasks on a small context even when a larger maximum is configured.
        # Source-edit calls retain literal code instead of summarizing it. For ASCII-heavy
        # code reserve at least one token per two bytes, and a full byte budget for Unicode.
        estimate = input_bytes
        if source_edit:
            text = prompt + reference
            ascii_bytes = sum(c.isascii() for c in text)
            estimate -= ascii_bytes // 2
        output_limit = 2048 if schema else 4096
        needed = overhead + estimate + output_limit + 256
        ctx = min(ctx, max(8192, ((needed + 2047)//2048)*2048))
        cap = min(ctx // 3, output_limit)
        payload = {"model": name, "stream": False}
        if "thinking" in metadata.get("capabilities", []) and (metadata.get("details") or {}).get("family") == "qwen3":
            payload["think"] = False
        def generate(instructions, message, output, format_schema=None, digest=False):
            request = dict(payload, messages=[{"role":"system","content":instructions},
                                               {"role":"user","content":message}],
                           options={"temperature":0.2, "num_ctx":ctx, "num_predict":output})
            if format_schema:
                request["format"] = format_schema
            answer = self.local_json("/api/chat", request, control)
            content = answer["message"]["content"]
            tokens = answer.get("eval_count", 0)
            if answer.get("done_reason") == "length" and not digest:
                if format_schema:
                    raise IncompleteAnswer("The delegation plan exceeded the model output limit.")
                for _ in range(2):
                    request["messages"] = [
                        {"role":"system","content":instructions},
                        {"role":"user","content":message},
                        {"role":"assistant","content":content[-256:]},
                        {"role":"user","content":"Continue exactly from the last character. Preserve open code fences. Output only the continuation."}]
                    if sum(len(m["content"].encode()) for m in request["messages"]) + output + 256 > ctx:
                        raise IncompleteAnswer("The answer exceeded the model context. Split the output by file or increase --context.")
                    answer = self.local_json("/api/chat", request, control)
                    content += answer["message"]["content"]
                    tokens += answer.get("eval_count", 0)
                    if answer.get("done_reason") != "length":
                        break
                else:
                    raise IncompleteAnswer("The answer exceeded two continuations. Split the output by file or increase --context.")
            if not content.strip():
                raise IncompleteAnswer("The model returned an empty answer.")
            return content.strip(), tokens

        # UTF-8 bytes provide a conservative budget for byte-fallback tokenizers.
        # Leave space for role delimiters, the schema, and generated tokens.
        cap = min(cap, max(128, ctx - overhead - 768))
        budget = ctx - overhead - cap
        if budget < 384:
            raise ValueError(f"{agent['name']}'s instructions, skills and roster exceed this model's context. "
                             "Use fewer or shorter skills, or increase --context.")
        if source_edit and estimate <= budget:
            return generate(system, prompt + ("\n\n"+reference if reference else ""), cap, schema)
        if len(prompt.encode()) > budget // 2:
            reference = prompt + "\n\n" + reference
            prompt = "Complete the assignment described in the supplied material."
        room = budget - len(prompt.encode()) - 4
        if len(reference.encode()) > room:
            if on_digest:
                on_digest()
            instruction = ("Summarize this material for another agent. Preserve requirements, filenames, facts, "
                           "decisions, corrections and unresolved questions, including those near the end.")
            chunk_size = max(256, ctx - len(instruction.encode()) - 800)
            while len(reference.encode()) > room:
                previous_size = len(reference.encode())
                chunks = []
                part, size = [], 0
                for char in reference:
                    width = len(char.encode())
                    if size + width > chunk_size:
                        chunks.append("".join(part))
                        part, size = [], 0
                    part.append(char)
                    size += width
                if part:
                    chunks.append("".join(part))
                per_chunk = max(32, min(384, room // (5 * len(chunks))))
                summaries = [generate(instruction, chunk, per_chunk, digest=True)[0] for chunk in chunks]
                reference = "\n".join(summaries)
                if len(reference.encode()) >= previous_size:
                    raise ValueError("The model could not condense its inputs. Increase --context or split the mission.")
        return generate(system, prompt + ("\n\n" + reference if reference else ""), cap, schema)

    def pull(self, name):
        with self.request("/api/pull", {"model": model_tag(name), "stream": True}, timeout=180) as response:
            for line in response:
                if line.strip():
                    event = json.loads(line)
                    if event.get("error"):
                        raise RuntimeUnavailable(str(event["error"]))
                    yield event
