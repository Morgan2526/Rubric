"""A local Qwen developer assistant. Run main.py with a prompt or interactively."""
import argparse
from http.client import HTTPConnection, HTTPException
import json
import sys


def post(path, payload, port):
    conn = HTTPConnection("127.0.0.1", port, timeout=180)
    try:
        conn.request("POST", path, json.dumps(payload).encode(), {"Content-Type": "application/json"})
        with conn.getresponse() as response:
            if response.status != 200:
                raise ValueError(f"Ollama returned HTTP {response.status}. Check ollama list and the selected model.")
            return json.load(response)
    finally:
        conn.close()


def main(argv=None, *, request=post, read=input, write=print):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prompt", nargs="?", help="One prompt, then exit")
    parser.add_argument("--port", type=int, default=11434)
    args = parser.parse_args(argv)
    model = "qwen3:8b"
    messages = [{"role": "system", "content": "Help the user develop and review software. Identify assumptions."}]
    try:
        metadata = request("/api/show", {"model": model}, args.port)
        if not metadata.get("model_info") or metadata.get("remote_model") or metadata.get("remote_host"):
            raise ValueError("Choose installed local qwen3:8b weights.")
        while True:
            prompt = args.prompt if args.prompt is not None else read("Prompt (exit to quit)> ")
            if prompt.strip().lower() in ("exit", "quit"):
                return 0
            if prompt.strip():
                messages.append({"role": "user", "content": prompt})
                answer = request("/api/chat", {"model": model, "messages": messages, "stream": False,
                                                "think": False}, args.port)
                content = answer["message"]["content"].strip()
                if not content:
                    raise ValueError("Ollama returned an empty answer.")
                messages.append({"role": "assistant", "content": content})
                write(content)
            if args.prompt is not None:
                return 0
    except (EOFError, KeyboardInterrupt):
        return 0
    except (OSError, HTTPException, KeyError, ValueError) as exc:
        write(f"Developer agent: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
