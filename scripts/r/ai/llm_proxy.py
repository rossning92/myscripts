"""Run outside the sandbox for chat_menu.py and coder.py.

Use --login for ChatGPT, or set OPENAI_API_KEY or OPENROUTER_API_KEY.
Anyone with access to this loopback port can use it.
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
    "openai": ("api.openai.com", "/v1/responses"),
    "openrouter": ("openrouter.ai", "/api/v1/responses"),
}
PORT = 38093
RESPONSES = "/v1/responses"
MAX_TOKENS = 8192
MAX_BYTES = 4 * 1024 * 1024


class Proxy(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_GET(self):
        if self.path != "/chatgpt/v1/models":
            return self.send_error(404)
        payload = json.dumps(chatgpt.model_ids()).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):
        plan = self.path == "/chatgpt" + RESPONSES
        if not plan and self.path != RESPONSES:
            return self.send_error(404)
        if self.headers.get("Transfer-Encoding"):
            return self.send_error(400)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= MAX_BYTES:
                return self.send_error(413)
            data = json.loads(self.rfile.read(size))
            model = data.get("model") if isinstance(data, dict) else None
            if not isinstance(model, str) or not re.fullmatch(
                r"[a-zA-Z0-9_.:-]+(?:/[a-zA-Z0-9_.:-]+)?", model
            ):
                return self.send_error(400, "Invalid model")
            tools = data.get("tools", [])
            if not isinstance(tools, list) or any(
                not isinstance(tool, dict) or tool.get("type") != "function"
                for tool in tools
            ):
                return self.send_error(400, "Only function tools are allowed")
            data["stream"] = True
            data["max_output_tokens"] = MAX_TOKENS
            data.pop("service_tier", None)
            data["store"] = False
            payload = json.dumps(data, allow_nan=False).encode()
        except (ValueError, RecursionError):
            return self.send_error(400, "Invalid request")

        if plan:
            provider = "openai"
            try:
                key = chatgpt.access_token()
            except Exception:
                return self.send_error(503, "ChatGPT unavailable. Check proxy sign-in.")
        else:
            provider = "openrouter" if "/" in model else "openai"
            key = self.server.keys.get(provider)
            if not key:
                return self.send_error(503, f"No {provider} key configured")
        host, path = UPSTREAMS[provider]
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        }
        upstream = http.client.HTTPSConnection(host, timeout=180)
        try:
            upstream.request("POST", path, payload, headers)
            response = upstream.getresponse()
            if response.status != 200:
                # Upstream errors can contain credential details.
                return self.send_error(502, f"Upstream returned HTTP {response.status}")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            while chunk := response.read1(65536):
                self.wfile.write(chunk)
        except (OSError, http.client.HTTPException):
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
