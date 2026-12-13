"""One isolated batch for the neumann-query skill. Read stdin, write only vectors.

Only the configured endpoint receives text. Never follow redirects, use environment
proxies, print request/response bodies or put a secret on the command line.
"""

import http.client
import json
import os
import sys
from urllib.parse import urlsplit


def encode(settings, texts):
    url = urlsplit(settings["endpoint"])
    if not url.hostname or url.username is not None or url.password is not None or url.query or url.fragment:
        raise ValueError("invalid endpoint")
    if url.scheme == "https":
        transport = http.client.HTTPSConnection
    elif url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}:
        transport = http.client.HTTPConnection
    else:
        raise ValueError("HTTPS required outside loopback")

    native = url.path.endswith("/api/embed")
    body = {"model": settings["model"], "input": texts}
    if native:
        body["truncate"] = False
    elif url.path.endswith("/embeddings"):
        body["encoding_format"] = "float"
    else:
        raise ValueError("unknown endpoint format")
    headers = {"Content-Type": "application/json"}
    if settings.get("api_key_env"):
        key = os.environ[settings["api_key_env"]]
        if not key:
            raise ValueError("empty key")
        headers["Authorization"] = f"Bearer {key}"

    conn = transport(url.hostname, url.port, timeout=settings["timeout"])
    try:
        conn.request("POST", url.path, json.dumps(body).encode(), headers)
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("embedding request refused")
        result = json.loads(response.read(16 * 1024 * 1024))
    finally:
        conn.close()
    if native:
        return result["embeddings"]
    rows = sorted(result["data"], key=lambda item: item["index"])
    if [row["index"] for row in rows] != list(range(len(texts))):
        raise ValueError("invalid response order")
    return [row["embedding"] for row in rows]


if __name__ == "__main__":
    try:
        request = json.load(sys.stdin.buffer)
        vectors = encode(request["settings"], request["texts"])
        print(json.dumps(vectors, allow_nan=False))
    except (OSError, ValueError, TypeError, KeyError, http.client.HTTPException):
        sys.exit(1)
