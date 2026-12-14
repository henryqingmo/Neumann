"""Bounded, read-only probes. Stream URLs and request headers never enter the vault."""
from contextlib import contextmanager
from http.client import HTTPSConnection, HTTPException
from http.server import BaseHTTPRequestHandler, HTTPServer
import ipaddress
import json
from pathlib import Path
import re
import secrets
import select
import socket
import threading
import time
from urllib.parse import urlsplit

import local_media
from local_media import MediaError

CDNS = ("googlevideo.com", "ytimg.com", "bilivideo.com", "bilivideo.cn", "biliimg.com", "hdslb.com")
# FFmpeg often seeks again after reading only the MP4 index or one keyframe.
BILIBILI_PROBE_CHUNK = 512 * 1024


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

    def remaining(self):
        self.timeout()
        available = self.limit - self.spent["bytes"]
        if available <= 0:
            raise MediaError("inspection byte budget exhausted")
        return available

    def read(self, stream, maximum):
        chunk = stream.read(min(self.remaining(), maximum))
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


def supported(url, *, document=False):
    parts = urlsplit(url)
    host = parts.hostname or ""
    return (parts.scheme == "https" and parts.username is None and parts.port in (443, None)
            and re.fullmatch(r"[a-z0-9.-]+", host) is not None
            and (document or any(host == h or host.endswith("." + h) for h in CDNS)))


@contextmanager
def request(url, budget, *, byte_range=None, document=False):
    if not supported(url, document=document):
        raise MediaError("unsupported resource location")
    parts = urlsplit(url)
    host = parts.hostname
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
def range_source(url, budget, *, chunk_size=None):
    """Give FFmpeg a short-lived local URL. Only relay partial reads of one fixed MP4."""
    token = "/" + secrets.token_hex(20)
    errors = []
    known_size = None

    class Relay(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            wanted = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", "bytes=0-"))
            if self.path != token or not wanted:
                self.send_error(400)
                return
            try:
                start = int(wanted[1])
                end = int(wanted[2]) if wanted[2] else None
                if (end is not None and end < start) or (known_size is not None and start >= known_size):
                    self.send_error(416)
                    return
                self.relay(start, end)
            except (OSError, ValueError, HTTPException, MediaError) as exc:
                errors.append(str(exc) if isinstance(exc, MediaError) else "remote frame unavailable")
                self.close_connection = True

        def relay(self, start, end):
            # Present one continuous response to FFmpeg, even across multiple CDN requests.
            nonlocal known_size
            initial = start
            while end is None or start <= end:
                limit = end
                if chunk_size is not None:
                    limit = start + min(chunk_size, budget.remaining()) - 1
                    if end is not None:
                        limit = min(limit, end)
                    if known_size is not None:
                        limit = min(limit, known_size - 1)
                wanted = f"bytes={start}-{limit if limit is not None else ''}"
                with request(url, budget, byte_range=wanted) as remote:
                    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", remote.getheader("Content-Range", ""))
                    if not match:
                        raise MediaError("incorrect remote range")
                    first, last, size = map(int, match.groups())
                    if (first != start or not first <= last < size or (limit is not None and last > limit)
                            or (known_size is not None and known_size != size)):
                        raise MediaError("incorrect remote range")
                    if start == initial:
                        if chunk_size is None:
                            end = last
                        else:
                            known_size = size
                            end = min(end, size - 1) if end is not None else size - 1
                        self.send_response(206)
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                        self.send_header("Content-Length", str(end - start + 1))
                        self.send_header("Content-Type", "video/mp4")
                        self.end_headers()
                        self.connection.settimeout(min(1, budget.timeout()))
                    while start <= last:
                        # FFmpeg can open the new seek before closing the old connection.
                        # Yield the single-threaded relay even if the old send buffer is full.
                        pending, writable, _ = select.select(
                            [self.server.socket], [self.connection], [], budget.timeout())
                        if pending or not writable:
                            return
                        chunk = budget.read(remote, min(32768, last - start + 1))
                        if not chunk:
                            raise MediaError("incomplete remote range")
                        try:
                            self.wfile.write(chunk)
                        except OSError:
                            return  # FFmpeg seeks by closing this request.
                        start += len(chunk)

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
        chunk_size = BILIBILI_PROBE_CHUNK if local_media.is_bilibili(source) else None
        if chunk_size is not None:
            candidates = [f for f in candidates if supported(f["url"])]
        if not candidates:
            raise MediaError("no seekable MP4 stream. Choose another source or acquisition plan")
        fmt = min(candidates, key=lambda f: (abs(f["width"]-width), f.get("acodec") != "none"))
        stream = range_source(fmt["url"], budget, chunk_size=chunk_size)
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
