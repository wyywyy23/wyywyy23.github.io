"""Sync public citation fields and one reviewed PDF per Zotero My Publications item.

Run make check-publications to preview or make sync-publications to update locally.
Requires running Zotero with Local API enabled and Poppler's pdftotext.
Review publication rights and the Git diff before publishing. Never auto-delete.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unicodedata
from urllib.parse import unquote, urlsplit
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
API = "http://127.0.0.1:23119/api/users/0/"
TYPES = {"journalArticle": "article", "conferencePaper": "inproceedings", "thesis": "phdthesis"}
DATA = "_data/publications.json"
BASE = "assets/publications/"
BIB = BASE + "publications.bib"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def get(route):
    with urlopen(API + route, timeout=30) as response:
        return response.read().decode()


def norm(text):
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", text).lower())


def author(c):
    return c.get("name") or " ".join(filter(None, [c.get("firstName"), c.get("lastName")]))


def collect():
    papers = []
    items = json.loads(get("publications/items/top"))
    require(items, "Empty My Publications")
    for item in items:
        m = item["data"]
        key = item["key"]
        kind = m["itemType"]
        require(kind in TYPES and m.get("inPublications"), f"Review item {key}: {kind}")
        title = m["title"].strip()
        date = item["meta"].get("parsedDate", "")
        require(re.fullmatch(r"\d{4}(-\d\d){0,2}", date), f"Check date for {title}")
        doi = re.sub(r"(?i)^https?://(dx\.)?doi\.org/", "", m.get("DOI", "").strip())
        require(not doi or re.fullmatch(r"10\.\d{4,9}/[^\s?#]+", doi), f"Check DOI for {title}")
        creators = [c for c in m["creators"] if c["creatorType"] == "author"]
        authors = [author(c) for c in creators]
        venue = (m.get("publicationTitle") or m.get("conferenceName")
                 or m.get("proceedingsTitle") or m.get("university"))
        require(title and authors and all(authors) and venue, f"Incomplete citation {key}")
        children = json.loads(get(f"items/{key}/children"))
        files = [x for x in children if x["data"]["itemType"] == "attachment"
                 and not x["data"].get("deleted")]
        require(len(files) == 1 and files[0]["data"].get("contentType") == "application/pdf",
                f"Expected one PDF for {title}, found {len(files)} attachments")
        attachment = files[0]
        url = urlsplit(get(f"items/{attachment['key']}/file/view/url").strip())
        require(url.scheme == "file" and not url.netloc, f"Missing local PDF for {title}")
        source = Path(unquote(url.path))
        require(source.is_file() and source.suffix.lower() == ".pdf", f"Unavailable PDF for {title}")
        data = source.read_bytes()
        require(data.startswith(b"%PDF-"), f"Invalid PDF for {title}")
        text = subprocess.check_output(["pdftotext", "-f", "1", "-l", "2", str(source), "-"])
        require(norm(title) and norm(title) in norm(text.decode(errors="replace")),
                f"PDF title mismatch for {title}")
        cite = m.get("citationKey") or key
        if not re.fullmatch("[A-Za-z0-9_-]+", cite):
            cite = key
        paper = dict(id=cite, type=TYPES[kind], date=date, title=title, authors=authors,
                     venue=venue, volume=m.get("volume", ""), issue=m.get("issue", ""),
                     pages=m.get("pages", "").replace("--", "-"), doi=doi,
                     pdf=f"files/{cite}.pdf")
        papers.append((paper, data, creators))
    return papers


def identity(p):
    return p["doi"].lower() or "title:" + norm(p["title"])


def merge(papers, old):
    # Reuse published URLs even when Zotero changes its citation keys.
    previous = {identity(p): p for p in old}
    require(len(previous) == len(old), "Duplicate existing identity")
    seen, ids, paths = set(), set(), set()
    for p, _, _ in papers:
        uid = identity(p)
        require(uid not in seen, f"Duplicate {uid}")
        seen.add(uid)
        if uid in previous:
            p.update({k: previous[uid][k] for k in ("id", "pdf")})
        path = Path(p["pdf"])
        require(path.parts[0] == "files" and ".." not in path.parts
                and path.suffix == ".pdf", "Unsafe PDF path")
        require(p["id"] not in ids and p["pdf"] not in paths, "Duplicate anchor or PDF")
        ids.add(p["id"])
        paths.add(p["pdf"])
    missing = previous.keys() - seen
    require(not missing, f"Review removed records or changed identifiers: {sorted(missing)}")
    papers.sort(key=lambda row: row[0]["id"])
    papers.sort(key=lambda row: row[0]["date"], reverse=True)


def tex(value):
    return re.sub(r"([&%$#_{}])", r"\\\1", value)


def bibtex(p, creators):
    venue = {"article": "journal", "inproceedings": "booktitle", "phdthesis": "school"}[p["type"]]
    names = ["{" + tex(c["name"]) + "}" if c.get("name") else
             ", ".join(tex(c[k]) for k in ("lastName", "firstName") if c.get(k)) for c in creators]
    fields = {"title": "{" + tex(p["title"]) + "}", "author": " and ".join(names),
              venue: tex(p["venue"]), "year": p["date"][:4], "month": p["date"][5:7],
              "volume": p["volume"], "number": p["issue"], "pages": p["pages"].replace("-", "--"),
              "doi": p["doi"], "file": p["pdf"]}
    lines = [f"  {k} = {{{v}}}" for k, v in fields.items() if v]
    return "@" + p["type"] + "{" + p["id"] + ",\n" + ",\n".join(lines) + "\n}\n"


def sync(write=False):
    papers = collect()
    old = json.loads((ROOT / DATA).read_text(encoding="utf8"))
    merge(papers, old)
    output = {BASE + p["pdf"]: data for p, data, _ in papers}
    output[BIB] = "\n".join(bibtex(p, c) for p, _, c in papers).encode()
    output[DATA] = (json.dumps([p for p, _, _ in papers], indent=2, ensure_ascii=False) + "\n").encode()
    changes = {}
    for name, content in output.items():
        dest = ROOT / name
        require(dest.resolve() == dest, f"Symlink in {name}")
        if dest.exists() and dest.read_bytes() == content:
            continue
        if name.endswith(".pdf") and dest.exists():
            require(any(BASE + p["pdf"] == name for p in old), f"Unmanaged file: {name}")
        changes[dest] = content
        print("Update" if dest.exists() else "Add", name, hashlib.sha256(content).hexdigest())
    if write:
        for dest, data in changes.items():
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
                tmp.write(data)
            os.chmod(tmp.name, 0o644)
            os.replace(tmp.name, dest)
    print(f"{len(papers)} publications, {len(changes)} files {'updated' if write else 'would change'}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true")
    try:
        sync(parser.parse_args().write)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"Sync stopped. Check Zotero Local API, PDFs and pdftotext. {error}")
