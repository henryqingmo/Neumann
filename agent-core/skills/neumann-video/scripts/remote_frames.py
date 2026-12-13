"""Bounded, read-only probes. Stream URLs and request headers never enter the vault."""
from contextlib import contextmanager
from http.client import HTTPSConnection, HTTPException
from http.server import BaseHTTPRequestHandler, HTTPServer
import ipaddress
import json
from pathlib import Path
import re
import secrets
import socket
import threading
import time
from urllib.parse import urlsplit

import local_media
from local_media import MediaError

CDNS = ("googlevideo.com", "ytimg.com", "bilivideo.com", "bilivideo.cn", "biliimg.com", "hdslb.com")


class Budget:
    def __init__(self, limits, spent):
        self.spent = spent
        self.limit = limits["max_download_mb"] * 1_000_000
        self.deadline = time.monotonic() + limits["timeout_seconds"] - spent["seconds"]

    def timeout(self):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise MediaError("inspection time budget exhausted")
        return left

    def read(self, stream, maximum):
        self.timeout()
        available = self.limit - self.spent["bytes"]
        if available <= 0:
            raise MediaError("inspection byte budget exhausted")
        chunk = stream.read(min(available, maximum))
        self.spent["bytes"] += len(chunk)
        return chunk


class PublicConnection(HTTPSConnection):
    def connect(self):
        # Pin the checked address while retaining the original TLS hostname.
        addresses = socket.getaddrinfo(self.host, 443, type=socket.SOCK_STREAM)
        for family, _, _, _, addr in addresses:
            ip = ipaddress.ip_address(addr[0])
            if not ip.is_global or ip.is_multicast:
                raise MediaError("private resource address refused")
        for _, _, _, _, addr in addresses:
            try:
                raw = socket.create_connection((addr[0], 443), timeout=self.timeout)
            except OSError:
                continue
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
            return
        raise MediaError("resource unreachable")


@contextmanager
def request(url, budget, *, byte_range=None, document=False):
    parts = urlsplit(url)
    host = parts.hostname or ""
    if (parts.scheme != "https" or parts.username is not None or parts.port not in (443, None)
            or not re.fullmatch(r"[a-z0-9.-]+", host)
            or not document and not any(host == h or host.endswith("." + h) for h in CDNS)):
        raise MediaError("unsupported resource location")
    headers = {"User-Agent": "Mozilla/5.0", "Accept-Encoding": "identity"}
    if "bilivideo" in host:
        headers["Referer"] = "https://www.bilibili.com/"
    if byte_range:
        headers["Range"] = byte_range
    client = PublicConnection(host, timeout=min(budget.timeout(), 12))
    try:
        client.request("GET", parts.path + ("?" + parts.query if parts.query else ""), headers=headers)
        response = client.getresponse()
        if response.status != (206 if byte_range else 200):
            raise MediaError("remote resource unavailable or byte ranges unsupported")
        yield response
    except (OSError, HTTPException, UnicodeError):
        raise MediaError("resource transfer interrupted") from None
    finally:
        client.close()


def download(url, budget, *, document=False):
    with request(url, budget, document=document) as response:
        length = int(response.getheader("Content-Length") or -1)
        if length > budget.limit - budget.spent["bytes"]:
            raise MediaError("resource exceeds inspection budget")
        data = bytearray()
        while len(data) != length:
            chunk = budget.read(response, 65536)
            if not chunk:
                if length != -1:
                    raise MediaError("incomplete inspection resource")
                break
            data.extend(chunk)
        return bytes(data)


@contextmanager
def range_source(url, budget):
    """Give FFmpeg a short-lived local URL. Only relay partial reads of one fixed MP4."""
    token = "/" + secrets.token_hex(20)
    errors = []

    class Relay(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            wanted = self.headers.get("Range", "bytes=0-")
            if self.path != token or not re.fullmatch(r"bytes=\d+-\d*", wanted):
                self.send_error(400)
                return
            try:
                with request(url, budget, byte_range=wanted) as remote:
                    content_range = remote.getheader("Content-Range", "")
                    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", content_range)
                    if not match or int(match[1]) != int(wanted[6:].split("-")[0]):
                        raise MediaError("incorrect remote range")
                    length = int(match[2]) - int(match[1]) + 1
                    self.send_response(206)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Range", content_range)
                    self.send_header("Content-Length", str(length))
                    self.send_header("Content-Type", "video/mp4")
                    self.end_headers()
                    while length > 0:
                        chunk = budget.read(remote, min(32768, length))
                        if not chunk:
                            break
                        try:
                            self.wfile.write(chunk)
                        except OSError:
                            return  # FFmpeg seeks by closing this request.
                        length -= len(chunk)
            except (OSError, ValueError, HTTPException, MediaError) as exc:
                errors.append(str(exc) if isinstance(exc, MediaError) else "remote frame unavailable")
                self.close_connection = True

    with HTTPServer(("127.0.0.1", 0), Relay) as server:
        thread = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{token}"
        except MediaError:
            if errors:
                raise MediaError(errors[-1]) from None
            raise
        finally:
            server.shutdown()
            thread.join()


def formats(source, budget):
    raw = local_media.run("yt-dlp", "--ignore-config", "--no-playlist", "--playlist-items", "1",
                          "--skip-download", "--dump-single-json", "--", source, timeout=budget.timeout())
    return json.loads(raw).get("formats", [])


def capture(source, formats, times, folder, width, budget):
    from contextlib import nullcontext
    local = isinstance(source, Path)
    if local:
        stream = nullcontext(source)
    else:
        candidates = [f for f in formats if f.get("ext") == "mp4" and f.get("protocol") == "https"
                      and f.get("vcodec") != "none" and f.get("url") and f.get("width")]
        if not candidates:
            raise MediaError("no seekable MP4 stream. Choose another source or acquisition plan")
        fmt = min(candidates, key=lambda f: (abs(f["width"]-width), f.get("acodec") != "none"))
        stream = range_source(fmt["url"], budget)
    rows = []
    with stream as uri:
        for seconds in times:
            name = f"probe-{width}-{seconds:.3f}.jpg"
            path = folder / name
            args = ["-protocol_whitelist", "file,pipe"] if local else ["-protocol_whitelist", "http,tcp", "-f", "mov"]
            local_media.run("ffmpeg", "-v", "error", "-nostdin", "-y", *args, "-ss", str(seconds),
                            "-i", uri, "-map", "0:v:0", "-frames:v", "1", "-vf",
                            f"scale=min({width}\\,iw):-2", "-q:v", "2", path, timeout=budget.timeout())
            if not path.is_file() or not path.stat().st_size:
                raise MediaError("cannot decode probe frame")
            rows.append({"seconds": seconds, "file": name, "width": width})
    return rows


def storyboard(formats, times, folder, budget):
    from io import BytesIO
    from PIL import Image
    choices = [f for f in formats if f.get("format_note") == "storyboard" and f.get("fragments")
               and f.get("columns") and f.get("rows") and f.get("fps")]
    if not choices:
        raise MediaError("no storyboard available. Try selected frames")
    board = max(choices, key=lambda f: f.get("width", 0))
    cols, rows = board["columns"], board["rows"]
    pages, results = {}, []
    for seconds in times:
        sheet, cell = divmod(int(seconds * board["fps"]), cols * rows)
        if sheet >= len(board["fragments"]):
            continue
        if sheet not in pages:
            data = download(board["fragments"][sheet]["url"], budget)
            pages[sheet] = Image.open(BytesIO(data))
        image = pages[sheet]
        x, y = cell % cols, cell // cols
        w, h = image.width // cols, image.height // rows
        tile = image.crop((x*w, y*h, (x+1)*w, (y+1)*h))
        name = f"board-{seconds:.3f}.jpg"
        tile.convert("RGB").save(folder / name)
        results.append({"seconds": seconds, "file": name, "width": w, "preview": True})
    return results
