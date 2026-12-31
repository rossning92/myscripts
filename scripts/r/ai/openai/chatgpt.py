"""Local ChatGPT plan access for Coder.

https://developers.openai.com/siwc/token-sharing-open-source/sign-in
"""

import base64
import hashlib
import json
import os
import secrets
import tempfile
import threading
import time
import uuid
import webbrowser
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import requests
from _filelock import FileLock

API = "https://api.openai.com/v1"
_ISSUER = "https://auth.openai.com"
_AUTH = _ISSUER + "/api/accounts"
_PLAN = "chatgpt.tokens.use.direct"
_DIR = Path.home() / ".config" / "llm-proxy"
_SESSION = _DIR / "session.json"
_MODELS = _DIR / "models.json"
_SESSION_LOCK = threading.Lock()


def _save(path, data):
    with tempfile.NamedTemporaryFile("w", dir=_DIR, delete=False) as f:
        json.dump(data, f)
    os.replace(f.name, path)


@contextmanager
def _lock():
    _DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Unix lockf coordinates processes but allows threads in the same process.
    name = "llm_proxy_" + hashlib.sha256(os.fsencode(_SESSION)).hexdigest()
    with _SESSION_LOCK, FileLock(name):
        yield


def _read():
    return json.loads(_SESSION.read_text()) if _SESSION.exists() else {}


def _authorize(account, verifier, nonce):
    state = secrets.token_urlsafe(32)
    result = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # The URL contains a one-time authorization code.

        def do_GET(self):
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            if url.path != "/auth/callback" or query.get("state") != [state]:
                self.send_error(400)
                return
            result.update({key: values[0] for key, values in query.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"Return to the LLM proxy terminal to check sign-in.")

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        redirect = f"http://127.0.0.1:{server.server_port}/auth/callback"
        digest = hashlib.sha256(verifier.encode()).digest()
        params = {
            "client_id": account.get("client_id", "dynamic_agent_client"),
            "ext_agent_host_id": account["host"],
            "response_type": "code",
            "redirect_uri": redirect,
            "scope": f"openid profile email offline_access resource.invoke {_PLAN}",
            "resource": API,
            "state": state,
            "nonce": nonce,
            "code_challenge_method": "S256",
            "code_challenge": base64.urlsafe_b64encode(digest).decode().rstrip("="),
        }
        if "client_id" not in account:
            params["agent_name_hint"] = "LLM Proxy"
        url = _AUTH + "/authorize?" + urlencode(params)
        print(
            f"Open this link on this computer to sign in with ChatGPT:\n{url}",
            flush=True,
        )
        webbrowser.open(url)
        deadline = time.monotonic() + 300
        while not result:
            server.timeout = deadline - time.monotonic()
            if server.timeout <= 0:
                raise TimeoutError("ChatGPT sign-in timed out.")
            server.handle_request()

    if "error" in result or not result.get("code"):
        raise RuntimeError("ChatGPT sign-in was cancelled or denied.")
    client = result.get("client_id", account.get("client_id"))
    if (
        not client
        or client == "dynamic_agent_client"
        or account.get("client_id", client) != client
    ):
        raise RuntimeError("Invalid ChatGPT client registration.")
    return client, result["code"], redirect


def _exchange(client, **grant):
    response = requests.post(
        _AUTH + "/oauth/token",
        data=dict(client_id=client, resource=API, **grant),
        timeout=20,
        allow_redirects=False,
    )
    if response.status_code in (400, 401):
        raise RuntimeError("ChatGPT authorization failed. Sign in again with --login.")
    response.raise_for_status()
    tokens = response.json()
    tokens["expires_at"] = time.time() + tokens["expires_in"]
    return tokens


def login():
    import jwt

    with _lock():
        account = _read()
        if not account:
            account = {"host": uuid.uuid4().urn}
            _save(_SESSION, account)
        verifier = secrets.token_urlsafe(48)
        nonce = secrets.token_urlsafe(32)
        client, code, redirect = _authorize(account, verifier, nonce)
        tokens = _exchange(
            client,
            grant_type="authorization_code",
            code=code,
            redirect_uri=redirect,
            code_verifier=verifier,
        )
        keys = jwt.PyJWKClient(_ISSUER + "/.well-known/jwks.json", timeout=15)
        key = keys.get_signing_key_from_jwt(tokens["id_token"])
        claims = jwt.decode(
            tokens["id_token"],
            key.key,
            algorithms=["RS256"],
            issuer=_ISSUER,
            audience=client,
            options={"require": ["exp", "sub", "nonce"]},
        )
        if (
            claims["nonce"] != nonce
            or account.get("sub", claims["sub"]) != claims["sub"]
        ):
            raise RuntimeError("ChatGPT identity check failed.")
        account.update(client_id=client, sub=claims["sub"], tokens=tokens)
        _MODELS.unlink(missing_ok=True)
        _save(_SESSION, account)
    list_models()


def access_token():
    with _lock():
        account = _read()
        tokens = account.get("tokens", {})
        if not tokens:
            raise RuntimeError(
                "Sign in with run_script r/ai/llm_proxy.py --login first."
            )
        if tokens["expires_at"] <= time.time() + 60:
            if not tokens.get("refresh_token"):
                raise RuntimeError(
                    "ChatGPT session expired. Sign in again with --login."
                )
            tokens.update(
                _exchange(
                    account["client_id"],
                    grant_type="refresh_token",
                    refresh_token=tokens["refresh_token"],
                )
            )
            _save(_SESSION, account)
        if _PLAN not in tokens.get("scope", "").split() or not tokens.get(
            "access_token"
        ):
            raise RuntimeError("Use --login and grant ChatGPT plan access.")
        return tokens["access_token"]


def list_models():
    response = requests.get(
        API + "/models",
        headers={"Authorization": "Bearer " + access_token()},
        timeout=20,
        allow_redirects=False,
    )
    response.raise_for_status()
    models = [m for m in response.json()["models"] if m["visibility"] == "list"]
    _save(_MODELS, [m["slug"] for m in models])
    print("Using ChatGPT plan. Manage usage at https://chatgpt.com/settings/usage")
    for model in models:
        print(f"coder -m llm_proxy:chatgpt/{model['slug']}  ({model['display_name']})")


def signed_in():
    return bool(_read().get("tokens"))


def model_ids() -> list[str]:
    try:
        slugs = json.loads(_MODELS.read_text())
    except FileNotFoundError:
        return []
    if not isinstance(slugs, list) or not all(isinstance(s, str) for s in slugs):
        raise ValueError("Invalid ChatGPT model catalog")
    return slugs


def logout():
    with _lock():
        account = _read()
        refresh = account.pop("tokens", {}).get("refresh_token")
        _save(_SESSION, account)
        _MODELS.unlink(missing_ok=True)
        print("Signed out locally.")
        if refresh:
            try:
                response = requests.post(
                    _AUTH + "/oauth/revoke",
                    data={
                        "client_id": account["client_id"],
                        "token": refresh,
                        "token_type_hint": "refresh_token",
                    },
                    timeout=15,
                    allow_redirects=False,
                )
                if response.status_code == 200:
                    return
            except requests.RequestException:
                pass
            print(
                "Revocation unconfirmed. Disconnect LLM Proxy in ChatGPT Settings."
            )
