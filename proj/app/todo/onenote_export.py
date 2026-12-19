#!/usr/bin/env python
"""Export a OneNote notebook (metadata + page content) for Copilot grounding.

Microsoft Copilot isn't grounded in OneNote data for personal/consumer
accounts, so this pulls the "Primary" notebook out via Microsoft Graph and
writes it to a OneDrive folder as plain files instead: one Markdown file per
page (mirroring the notebook's section/section-group structure as nested
folders), embedded images and file attachments downloaded alongside each page
and referenced by local relative path, and a CSV manifest of every page's
metadata (notebook, section path, title, id, dates, order, web link).

Needs the `Notes.Read` Graph scope -- see README.md's "Scopes used" section
for adding it to the Entra app registration and re-consenting.

Usage:
    .venv/bin/python onenote_export.py [--notebook NAME] [--out DIR] [--dry-run]
"""
import argparse
import csv
import mimetypes
import os
import re
import sys
import time

import requests
from bs4 import BeautifulSoup
from markdownify import markdownify

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

from todo.auth import get_cached_token  # noqa: E402

GRAPH_API_BASE = "https://graph.microsoft.com/v1.0"
DEFAULT_NOTEBOOK = "Primary"
EXPORT_DIR_WINDOWS = r"C:\Users\tc-ma\OneDrive\Documents\M365 Export"
MANIFEST_NAME = "_manifest.csv"

_EXT_BY_CONTENT_TYPE = {
    "image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif",
    "image/bmp": ".bmp", "image/tiff": ".tiff", "image/svg+xml": ".svg",
    "application/pdf": ".pdf",
}


def _resolve_windows_path(path: str) -> str:
    """Translate a Windows path for the OS this process actually runs on.

    Under WSL, Windows drives are mounted at /mnt/<drive-letter>/... -- this
    dev setup runs there, so that's the translation actually exercised. Left
    as a no-op on native Windows (or anything else) rather than guessing.
    """
    m = re.match(r"^([A-Za-z]):\\(.*)$", path)
    if os.name != "nt" and m:
        drive, rest = m.group(1).lower(), m.group(2).replace("\\", "/")
        return f"/mnt/{drive}/{rest}"
    return path


_INVALID_FILENAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def _safe_filename(name: str, fallback: str, maxlen: int = 120) -> str:
    """Make a title safe as a Windows filename/folder component.

    OneNote titles can contain characters Windows forbids in filenames, can
    be blank, and duplicate titles are explicitly allowed within one section
    -- none of which a plain filesystem path tolerates.
    """
    name = _INVALID_FILENAME.sub("_", (name or "").strip()).strip(". ")
    if not name:
        name = fallback
    return name[:maxlen]


def _dedupe_path(path: str) -> str:
    """Append a numeric suffix if `path` already exists on disk."""
    if not os.path.exists(path):
        return path
    root, ext = os.path.splitext(path)
    for i in range(2, 1000):
        candidate = f"{root} ({i}){ext}"
        if not os.path.exists(candidate):
            return candidate
    return path  # give up gracefully rather than loop forever


def _request(method: str, url: str, headers: dict, **kwargs):
    """A requests call that keeps retrying on Graph throttling (429) and on
    plain network hiccups (timeouts, connection resets).

    A single retry (the original behavior here) was enough for an isolated
    429, but a real sustained throttle window -- e.g. after a burst of many
    requests in a short time, which a notebook with hundreds of pages can
    trigger -- can outlast that, so this honors Retry-After and keeps going
    across several attempts instead of surfacing a 429 as a hard failure
    after one try. A daemon meant to run for weeks will also eventually hit
    an ordinary transient network error with nothing to do with Graph at
    all; those get the same retry-with-backoff rather than killing a cycle.
    """
    last_exc = None
    for attempt in range(6):
        try:
            resp = requests.request(method, url, headers=headers, timeout=30, **kwargs)
        except requests.exceptions.RequestException as e:
            last_exc = e
            wait = min(5 * (attempt + 1), 30)
            print(f"[OneNote] network error (attempt {attempt + 1}/6), waiting {wait}s: {e}")
            time.sleep(wait)
            continue
        if resp.status_code == 429:
            wait = float(resp.headers.get("Retry-After", 5)) or 5
            print(f"[OneNote] throttled (attempt {attempt + 1}/6), waiting {wait:.0f}s: {url}")
            time.sleep(wait)
            continue
        return resp
    if last_exc is not None:
        # Every attempt failed at the network layer, not just with a bad
        # HTTP status -- there's no response object a caller's usual
        # `resp.status_code != 200` check could inspect, so this has to
        # raise rather than return something. A persistent 429, by
        # contrast, still returns that last real (bad) response below,
        # exactly as before, so existing callers' status-code handling is
        # unaffected.
        raise RuntimeError(f"network error on {url} after repeated retries: {last_exc}")
    return resp


def _paginate(url: str, headers: dict, params: dict = None):
    """Yield every item across a Graph collection's @odata.nextLink pages."""
    while url:
        resp = _request("GET", url, headers, params=params)
        params = None  # nextLink already carries the query string
        if resp.status_code != 200:
            raise RuntimeError(f"GET {url} -> HTTP {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
        yield from data.get("value", [])
        url = data.get("@odata.nextLink")


def find_notebook(headers: dict, name: str) -> dict:
    """Return the notebook dict matching `name` (case-insensitive), or raise
    with the list of available notebooks if there's no match."""
    notebooks = list(_paginate(f"{GRAPH_API_BASE}/me/onenote/notebooks", headers))
    for nb in notebooks:
        if (nb.get("displayName") or "").strip().lower() == name.strip().lower():
            return nb
    available = ", ".join(repr(nb.get("displayName")) for nb in notebooks) or "(none returned)"
    raise RuntimeError(f"No notebook named {name!r} -- available: {available}")


def walk_sections(headers: dict, notebook_id: str):
    """Yield (section_path, section_dict) for every section in a notebook,
    walking section groups recursively. section_path is the list of section
    group / notebook names leading to it, for mirroring as nested folders."""
    def sections_of(kind: str, obj_id: str, path: list):
        for s in _paginate(f"{GRAPH_API_BASE}/me/onenote/{kind}/{obj_id}/sections", headers):
            yield path, s
        for sg in _paginate(f"{GRAPH_API_BASE}/me/onenote/{kind}/{obj_id}/sectionGroups", headers):
            yield from sections_of("sectionGroups", sg["id"], path + [sg.get("displayName", "")])

    yield from sections_of("notebooks", notebook_id, [])


def list_pages(headers: dict, section_id: str):
    """Yield page metadata dicts for one section, in their display order."""
    url = f"{GRAPH_API_BASE}/me/onenote/sections/{section_id}/pages"
    params = {"$select": "id,title,createdDateTime,lastModifiedDateTime,level,order,links",
              "$top": 100, "$orderby": "order"}
    yield from _paginate(url, headers, params)


def find_section_group(headers: dict, notebook_id: str, name: str):
    """Find a section group anywhere in a notebook by exact (case-insensitive)
    displayName. Returns its dict, or None. Used for the "(19) Other" fallback
    target when backfilling a task with no matching section."""
    def search(kind: str, obj_id: str):
        for sg in _paginate(f"{GRAPH_API_BASE}/me/onenote/{kind}/{obj_id}/sectionGroups", headers):
            if (sg.get("displayName") or "").strip().lower() == name.strip().lower():
                return sg
            found = search("sectionGroups", sg["id"])
            if found:
                return found
        return None
    return search("notebooks", notebook_id)


def create_section(headers: dict, parent_kind: str, parent_id: str, name: str):
    """Create a new section under a notebook or section group (parent_kind is
    "notebooks" or "sectionGroups"). Returns the created section's dict."""
    resp = _request("POST", f"{GRAPH_API_BASE}/me/onenote/{parent_kind}/{parent_id}/sections",
                     headers, json={"displayName": name})
    if resp.status_code not in (200, 201):
        raise RuntimeError(f"couldn't create section {name!r}: HTTP {resp.status_code}: {resp.text[:300]}")
    return resp.json()


def create_page(headers: dict, section_id: str, html_content: str):
    """Create a new page in a section from a full HTML document (no embedded
    binary parts -- see create_page_with_parts for that). Returns the created
    page's dict (id, title, links, etc.)."""
    page_headers = dict(headers, **{"Content-Type": "application/xhtml+xml"})
    resp = _request("POST", f"{GRAPH_API_BASE}/me/onenote/sections/{section_id}/pages",
                     page_headers, data=html_content.encode("utf-8"))
    if resp.status_code not in (200, 201):
        raise RuntimeError(f"couldn't create page: HTTP {resp.status_code}: {resp.text[:300]}")
    return resp.json()


def create_page_with_parts(headers: dict, section_id: str, html_content: str, parts: dict):
    """Create a new page whose HTML embeds real images/files.

    `parts` is {part_name: (content_type, bytes)}. The HTML must reference
    each part as OneNote expects -- an image via
    `<img src="name:PART_NAME" />`, a file attachment via
    `<object data-attachment="filename.ext" type="CONTENT_TYPE"
    data="name:PART_NAME" />` -- the same "name:" scheme Graph itself uses
    when a page's own content already has embedded resources (see
    process_page_html/export for the read side of this).

    This is a multipart/form-data POST, unlike create_page's plain-HTML one;
    `requests`' `files=` sets the correct Content-Type (with boundary)
    itself, so the headers passed in must NOT already carry one.
    """
    files = {"Presentation": ("Presentation", html_content.encode("utf-8"), "text/html")}
    for name, (content_type, data) in parts.items():
        files[name] = (name, data, content_type)
    resp = _request("POST", f"{GRAPH_API_BASE}/me/onenote/sections/{section_id}/pages",
                     headers, files=files)
    if resp.status_code not in (200, 201):
        raise RuntimeError(f"couldn't create page: HTTP {resp.status_code}: {resp.text[:300]}")
    return resp.json()


def _strip_emoji_prefix(name: str) -> str:
    """Drop a leading emoji/symbol run, keeping the rest of the text and its
    casing intact -- unlike _norm (screenshot_to_group_config.py) or
    _norm_list_name (state.py), which also lowercase for matching purposes.
    This is for names meant to be *displayed* (a new section's title), not
    matched."""
    return re.sub(r"^[^\w]+", "", name or "").strip()


def _download_resource(headers: dict, url: str, dest_dir: str, preferred_name: str = "") -> str:
    """Download one embedded image/attachment; return its filename on disk."""
    resp = _request("GET", url, headers)
    if resp.status_code != 200:
        raise RuntimeError(f"HTTP {resp.status_code}")
    content_type = resp.headers.get("Content-Type", "").split(";")[0].strip()
    # The curated table covers the common OneNote cases with our preferred
    # spelling (.jpg not .jpeg). A real filename extension comes next, ahead
    # of the stdlib's broader MIME guess -- confirmed live that OneNote can
    # serve a freshly-created resource as generic application/octet-stream
    # regardless of its real type, and mimetypes resolves that to ".bin",
    # which is a *truthy* answer that would otherwise short-circuit past a
    # perfectly good extension already sitting in the filename. mimetypes
    # only gets the last word when there's no filename hint to fall back on.
    ext = (_EXT_BY_CONTENT_TYPE.get(content_type)
           or os.path.splitext(preferred_name)[1]
           or mimetypes.guess_extension(content_type, strict=False)
           or ".bin")
    base = _safe_filename(os.path.splitext(preferred_name)[0], "resource") or "resource"
    base = re.sub(r"\s+", "_", base)  # keep it a plain token inside a Markdown link
    os.makedirs(dest_dir, exist_ok=True)
    path = _dedupe_path(os.path.join(dest_dir, base + ext))
    with open(path, "wb") as f:
        f.write(resp.content)
    return os.path.basename(path)


def process_page_html(html: str, headers: dict, resources_dir: str, resources_relpath: str):
    """Download every embedded image/attachment and rewrite the HTML to
    reference the local copy by relative path, so the Markdown conversion
    below still resolves to real local files rather than dead Graph links.

    Best-effort per resource: a single failed download is left as a text
    placeholder rather than aborting the whole page.
    """
    soup = BeautifulSoup(html, "html.parser")
    downloaded = 0

    for img in soup.find_all("img"):
        src = img.get("data-fullres-src") or img.get("src")
        if not src:
            continue
        try:
            # Graph gives images an opaque resource id, no real filename -- an
            # alt text (when present and not just a generic placeholder) makes
            # a much more useful name than "resource.png" x N.
            alt = (img.get("alt") or "").strip()
            preferred = alt if alt and alt.lower() not in ("image", "picture") else ""
            fname = _download_resource(headers, src, resources_dir, preferred)
            img["src"] = f"{resources_relpath}/{fname}"
            for attr in ("data-fullres-src", "data-fullres-src-type", "data-src-type", "width", "height"):
                if attr in img.attrs:
                    del img.attrs[attr]
            downloaded += 1
        except Exception as e:
            img.replace_with(soup.new_string(f"[image omitted: {e}]"))

    for obj in soup.find_all("object"):
        data_url = obj.get("data")
        if not data_url:
            continue
        attachment_name = obj.get("data-attachment", "")
        try:
            fname = _download_resource(headers, data_url, resources_dir, attachment_name)
            link = soup.new_tag("a", href=f"{resources_relpath}/{fname}")
            link.string = attachment_name or fname
            obj.replace_with(link)
            downloaded += 1
        except Exception as e:
            obj.replace_with(soup.new_string(f"[attachment omitted: {attachment_name or '?'}: {e}]"))

    return str(soup), downloaded


MANIFEST_FIELDS = ["notebook", "section_path", "page_title", "page_id", "created",
                   "last_modified", "level", "order", "relative_path", "web_url"]


def plan_export(headers: dict, notebook_name: str, out_dir: str = None):
    """Resolve the notebook and enumerate every page up front (fast, metadata
    only), so a caller can show accurate progress before the slow part --
    fetching each page's content and resources -- starts.

    Returns (out_dir, notebook, plan) where plan is a list of
    (section_path, section, page) in the order they'll be exported.
    """
    out_dir = _resolve_windows_path(out_dir or EXPORT_DIR_WINDOWS)
    notebook = find_notebook(headers, notebook_name)
    plan = [
        (section_path, section, page)
        for section_path, section in walk_sections(headers, notebook["id"])
        for page in list_pages(headers, section["id"])
    ]
    return out_dir, notebook, plan


def export_one_page(headers: dict, out_dir: str, nb_folder: str, section_path: list,
                     section: dict, page: dict, existing_relative_path: str = None) -> tuple[dict, int]:
    """Fetch, convert, and write one page. Returns (manifest_row, n_resources).

    `existing_relative_path`, when given, is where *this same page* was
    written last time (a caller tracking state across runs -- currently only
    grounding_watcher.py -- passes it for a page it already knows). That
    file gets overwritten in place. Without it, `_dedupe_path` treats "a
    file already exists at the natural path" as a genuine title collision
    with some *other* page and appends "(2)" -- correct the first time two
    different pages share a title, but wrong for re-exporting a page against
    its own prior output, which would otherwise pick up a fresh, needless
    "(2)"/"(3)"/... suffix on every single update forever.

    Blocking -- meant to run in a thread (the CLI's own loop, or a caller
    driving progress one page at a time, e.g. the Todo app's event loop).
    """
    title = page.get("title") or "Untitled"
    section_dir = os.path.join(out_dir, nb_folder, *[
        _safe_filename(p, "Section") for p in section_path + [section.get("displayName", "")]
    ])
    os.makedirs(section_dir, exist_ok=True)

    if existing_relative_path:
        md_path = os.path.join(out_dir, existing_relative_path)
    else:
        base_name = _safe_filename(title, f"page-{page['id'][-8:]}")
        md_path = _dedupe_path(os.path.join(section_dir, base_name + ".md"))
    resources_dirname = os.path.splitext(os.path.basename(md_path))[0] + "_resources"

    resp = _request("GET", f"{GRAPH_API_BASE}/me/onenote/pages/{page['id']}/content", headers)
    if resp.status_code != 200:
        print(f"[OneNote] WARNING: couldn't fetch content for {title!r}: HTTP {resp.status_code}")
        html, n_resources = f"<p>[content unavailable: HTTP {resp.status_code}]</p>", 0
    else:
        html, n_resources = process_page_html(
            resp.text, headers,
            os.path.join(section_dir, resources_dirname),
            resources_dirname,
        )

    md = markdownify(html, heading_style="ATX", bullets="-").strip() + "\n"
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(f"# {title}\n\n" + md)

    manifest_row = {
        "notebook": None,  # filled in by the caller, which has the notebook name
        "section_path": " / ".join(section_path + [section.get("displayName", "")]),
        "page_title": title,
        "page_id": page["id"],
        "created": page.get("createdDateTime", ""),
        "last_modified": page.get("lastModifiedDateTime", ""),
        "level": page.get("level", ""),
        "order": page.get("order", ""),
        "relative_path": os.path.relpath(md_path, out_dir),
        "web_url": (page.get("links") or {}).get("oneNoteWebUrl", {}).get("href", ""),
    }
    return manifest_row, n_resources


def write_manifest(out_dir: str, manifest_rows: list):
    with open(os.path.join(out_dir, MANIFEST_NAME), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=MANIFEST_FIELDS)
        w.writeheader()
        w.writerows(manifest_rows)


def export_onenote(notebook_name: str = DEFAULT_NOTEBOOK, out_dir: str = None,
                    dry_run: bool = False, progress_cb=None):
    """Export one notebook's pages to Markdown + a metadata manifest, start
    to finish. progress_cb(done, total, label), if given, is called after
    each page instead of printing. Returns (out_dir, page_count, resource_count).
    """
    token = get_cached_token()
    if not token:
        raise RuntimeError("No Graph token -- sign in via the app first")
    headers = {"Authorization": f"Bearer {token}"}

    out_dir, notebook, plan = plan_export(headers, notebook_name, out_dir)
    print(f"[OneNote] Notebook: {notebook['displayName']!r} ({notebook['id']})")
    print(f"[OneNote] {len(plan)} page(s) across "
          f"{len({s['id'] for _, s, _ in plan})} section(s)")

    if dry_run:
        for section_path, section, page in plan:
            print(f"  {' / '.join(section_path + [section.get('displayName', '')])} "
                  f"-- {page.get('title') or '(untitled)'}")
        return out_dir, len(plan), 0

    os.makedirs(out_dir, exist_ok=True)
    nb_folder = _safe_filename(notebook["displayName"], "Notebook")
    manifest_rows = []
    resource_count = 0

    for i, (section_path, section, page) in enumerate(plan, 1):
        row, n_resources = export_one_page(headers, out_dir, nb_folder, section_path, section, page)
        row["notebook"] = notebook["displayName"]
        manifest_rows.append(row)
        resource_count += n_resources
        if progress_cb:
            progress_cb(i, len(plan), row["page_title"])
        else:
            print(f"[OneNote] [{i}/{len(plan)}] {row['page_title']}")

    write_manifest(out_dir, manifest_rows)
    return out_dir, len(plan), resource_count


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--notebook", default=DEFAULT_NOTEBOOK,
                    help=f"notebook display name to export (default: {DEFAULT_NOTEBOOK!r})")
    ap.add_argument("-o", "--out", default=None,
                    help="output directory (default: the M365 Export OneDrive folder)")
    ap.add_argument("--dry-run", action="store_true",
                    help="list what would be exported without downloading anything")
    args = ap.parse_args()

    try:
        out_dir, n_pages, n_resources = export_onenote(args.notebook, args.out, args.dry_run)
    except RuntimeError as e:
        msg = str(e)
        if "HTTP 401" in msg or "HTTP 403" in msg:
            sys.exit(
                f"{msg}\n\n"
                "This almost always means the cached token doesn't carry the Notes.Read "
                "scope yet -- see README.md's \"Scopes used\" section: add Notes.Read to "
                "the Entra app registration's API permissions, delete .msal_token_cache.bin, "
                "and sign in again so it actually gets consented to."
            )
        sys.exit(msg)
    if args.dry_run:
        print(f"\n[OneNote] --dry-run: {n_pages} page(s) would be exported to {out_dir}")
    else:
        print(f"\n[OneNote] Exported {n_pages} page(s), {n_resources} resource(s), to {out_dir}")


if __name__ == "__main__":
    main()
