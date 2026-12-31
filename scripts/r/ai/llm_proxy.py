"""Run outside the sandbox.

Set LLM_PROXY_URL=http://127.0.0.1:38093/v1 in Coder.

Model prefixes:
  chatgpt/    ChatGPT subscription (--login)
  openai/     OPENAI_API_KEY
  openrouter/ OPENROUTER_API_KEY

Anyone with access to this loopback port can use it.
Coder sends a stable session_id per conversation for OpenAI prompt caching.
"""

import argparse
import http.client
import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ai.openai import chatgpt
from utils.host_command_broker import SOCKET_PATH

UPSTREAMS = {
    "openai": ("api.openai.com", ""),
    "openrouter": ("openrouter.ai", "/api"),
}
PORT = 38093
RESPONSES = "/v1/responses"
IMAGES = "/v1/images/generations"
MAX_TOKENS = 8192
MAX_BYTES = 4 * 1024 * 1024
MAX_REFERENCE_BYTES = 32 * 1024 * 1024


class Proxy(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_GET(self):
        if self.path != "/v1/models":
            return self.send_error(404)
        try:
            models = [
                {"id": f"chatgpt/{slug}", "object": "model"}
                for slug in chatgpt.model_ids()
            ]
        except (OSError, ValueError):
            return self.send_error(503, "Refresh the catalog with --chatgpt-models")
        payload = json.dumps({"object": "list", "data": models}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):
        if self.path not in (RESPONSES, IMAGES):
            return self.send_error(404)
        is_image = self.path == IMAGES
        if self.headers.get("Transfer-Encoding"):
            return self.send_error(400)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            limit = MAX_REFERENCE_BYTES if is_image else MAX_BYTES
            if not 0 < size <= limit:
                return self.send_error(413)
            data = json.loads(self.rfile.read(size))
            model = data.get("model") if isinstance(data, dict) else None
            if not isinstance(model, str):
                return self.send_error(400, "Missing model")
            provider, _, slug = model.partition("/")
            subscription = provider == "chatgpt"
            if subscription:
                if is_image:
                    return self.send_error(400, "ChatGPT only supports chat")
                provider = "openai"
            if provider not in UPSTREAMS:
                return self.send_error(400, "Expected chatgpt/, openai/ or openrouter/")
            pattern = r"[a-zA-Z0-9_.:-]+"
            if provider == "openrouter":
                pattern += r"(?:/[a-zA-Z0-9_.:-]+)?"
            if not re.fullmatch(pattern, slug):
                return self.send_error(400, "Invalid model")
            data["model"] = slug
            if is_image:
                if provider == "openai" and size > MAX_BYTES:
                    return self.send_error(413)
                prompt = data.get("prompt")
                if not isinstance(prompt, str) or not prompt.strip():
                    return self.send_error(400, "Missing image prompt")
                if data.get("stream") or data.get("n", 1) != 1 or "tools" in data:
                    return self.send_error(400, "Expected a single non-streaming image")
            else:
                tools = data.get("tools", [])
                if not isinstance(tools, list) or any(
                    not isinstance(tool, dict) or tool.get("type") != "function"
                    for tool in tools
                ):
                    return self.send_error(400, "Only function tools are allowed")
                data["stream"] = True
                data["max_output_tokens"] = MAX_TOKENS
                data["store"] = False
            data.pop("service_tier", None)
            payload = json.dumps(data, allow_nan=False).encode()
        except (ValueError, RecursionError):
            return self.send_error(400, "Invalid request")

        if subscription:
            try:
                key = chatgpt.access_token()
            except Exception:
                return self.send_error(503, "ChatGPT unavailable. Check proxy sign-in.")
        else:
            key = self.server.keys.get(provider)
        if not key:
            return self.send_error(503, "Selected credentials unavailable")
        host, prefix = UPSTREAMS[provider]
        path = prefix + self.path
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        }
        if provider == "openai" and not is_image:
            session_id = self.headers.get("session_id")
            if session_id and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", session_id):
                headers["session_id"] = session_id
        upstream = http.client.HTTPSConnection(host, timeout=180)
        response = None
        try:
            upstream.request("POST", path, payload, headers)
            response = upstream.getresponse()
            if response.status != 200:
                # Upstream errors can contain credential details.
                return self.send_error(502, f"Upstream returned HTTP {response.status}")
            self.send_response(200)
            content_type = "application/json" if is_image else "text/event-stream"
            self.send_header("Content-Type", content_type)
            self.end_headers()
            while chunk := response.read1(65536):
                self.wfile.write(chunk)
        except (OSError, http.client.HTTPException):
            if is_image and response is None:
                # A dropped connection makes Coder retry a potentially paid generation.
                return self.send_error(502, "Image request failed upstream")
            self.close_connection = True
        finally:
            upstream.close()


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    auth = parser.add_mutually_exclusive_group()
    auth.add_argument("--login", action="store_true", help="sign in with ChatGPT")
    auth.add_argument("--logout", action="store_true", help="sign out of ChatGPT")
    auth.add_argument(
        "--chatgpt-models", action="store_true", help="refresh and list models"
    )
    args = parser.parse_args()
    if Path(SOCKET_PATH).is_socket():
        parser.error("Run the LLM proxy in a host terminal outside the sandbox.")
    try:
        if args.login:
            return chatgpt.login()
        if args.logout:
            return chatgpt.logout()
        if args.chatgpt_models:
            return chatgpt.list_models()
    except Exception as exc:
        parser.error(str(exc))

    keys = {
        provider: os.environ.pop(f"{provider.upper()}_API_KEY", "").strip()
        for provider in UPSTREAMS
    }
    if not any(keys.values()) and not chatgpt.signed_in():
        parser.error("Use --login or set OPENAI_API_KEY or OPENROUTER_API_KEY")

    with ThreadingHTTPServer(("127.0.0.1", PORT), Proxy) as server:
        server.keys = keys
        print(
            f"LLM proxy running at http://127.0.0.1:{server.server_port}/v1", flush=True
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
