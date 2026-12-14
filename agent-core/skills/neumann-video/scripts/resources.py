"""Discover inert study material. The planner can select IDs, never arbitrary paths or URLs."""
import json
from pathlib import Path
import re

from local_media import run, MediaError
from remote_frames import download
from video_download import digest, save

LINK = re.compile(r"""https?://[^\s<>"']+""", re.I)
GITHUB = re.compile(r"https://github\.com/([\w.-]+)/([\w.-]+)(?:/blob/([\w./-]+))?/?")
MAX_PAGES = 200


def metadata(description, chapters, thumbnail):
    description = description if isinstance(description, str) else ""
    found = {}
    for match in LINK.finditer(description):
        url = match[0].rstrip(".,);]")
        if not re.fullmatch(r"https://[\w.-]+/[\w./~-]+", url) or ".." in url:
            continue
        if GITHUB.fullmatch(url):
            found[url] = "github"
        elif url.lower().endswith(".pdf"):
            found[url] = "pdf"
        elif re.fullmatch(r"https://arxiv.org/abs/[\w.-]+", url):
            found[url.replace("/abs/", "/pdf/")] = "pdf"
    safe = [{"title": LINK.sub("[link]", str(c.get("title", "")))[:200], "start": c["start_time"]}
            for c in (chapters if isinstance(chapters, list) else [])
            if isinstance(c, dict) and type(c.get("start_time")) in (int, float)]
    result = {"description": LINK.sub("[link]", description)[:12000], "chapters": safe,
              "resources": [{"source": u, "type": k} for u, k in found.items()][:30]}
    if isinstance(thumbnail, str) and re.fullmatch(r"https://[\w.-]+/[\w./-]+", thumbnail):
        result["thumbnail"] = thumbnail
    return result


def inventory(meta, attachments, allowed):
    documents = []
    for item in attachments:
        path = Path(item)
        documents.append({"source": path.name, "attachment": len(documents), "sha256": digest(path),
                          "type": "pdf" if path.suffix.lower() == ".pdf" else "text"})
    for item in meta.get("resources", []):
        documents.append({**item, "available": allowed})
    return [{**item, "id": f"d{i+1}"} for i, item in enumerate(documents)]


def get(item, folder, options, budget):
    """Download once to the job's private directory. Return complete page text."""
    key = item["id"]
    if not re.fullmatch(r"d[1-9]\d*", key):
        raise MediaError("invalid document ID")
    pdf = item["type"] == "pdf"
    name = key + (".pdf" if pdf else ".txt")
    target, record = folder / name, folder / (key + ".json")
    if record.exists() and target.exists():
        cached = json.loads(record.read_text())
        if digest(target) == cached["sha256"]:
            return cached
    if "attachment" in item:
        source = Path(options["resources"][item["attachment"]])
        if source.stat().st_size > budget.limit - budget.spent["bytes"] or digest(source) != item["sha256"]:
            raise MediaError("attachment changed or exceeds inspection budget")
        with source.open("rb") as f:
            data = budget.read(f, source.stat().st_size)
    else:
        if not options["allow_resources"] or not item.get("available"):
            raise MediaError("remote documents require --allow-resources")
        url = item["source"]
        if item["type"] == "github":
            user, repo, blob = GITHUB.fullmatch(url).groups()
            url = f"https://raw.githubusercontent.com/{user}/{repo}/{blob or 'HEAD/README.md'}"
        data = download(url, budget, document=True)
    if pdf and not data.startswith(b"%PDF-") or not pdf and b"\x00" in data:
        raise MediaError("unsupported document format")
    target.write_bytes(data)
    if pdf:
        text = run("pdftotext", "-layout", "-enc", "UTF-8", target, "-", timeout=budget.timeout())
        pages = text.removesuffix("\f").split("\f")
        if len(pages) > MAX_PAGES:
            raise MediaError("PDF has too many pages. Attach a relevant extract")
    else:
        pages = [data.decode("utf-8", errors="replace")]
    rows = [{"id": f"{key}:p{i}", "page": i, "text": page.strip(), "file": "documents/" + name,
             "source": item["source"], "type": item["type"]} for i, page in enumerate(pages, 1)]
    result = {"file": name, "sha256": digest(target), "pages": rows}
    save(record, result)
    return result


def render_page(pdf, page, target, timeout=30):
    run("pdftoppm", "-singlefile", "-f", str(page), "-l", str(page), "-scale-to", "1440",
        "-jpeg", pdf, target.with_suffix(""), timeout=timeout)
