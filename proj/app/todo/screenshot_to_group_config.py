#!/usr/bin/env python
"""Convert a To-Do "groups and lists" screenshot into group_to_list.csv.

The Microsoft To-Do sidebar renders as several side-by-side columns purely to
fit the screen -- it's really one long list read column by column, left to
right. Within it, group names sit at the first indentation level and list
names at the second; everything else visible (folder/list-type icons, expand
chevrons, the little unread-count badges) is decoration, not data.

This script OCRs a screenshot of that layout (Tesseract, via pytesseract) and
reconstructs it into the flat CSV state.py reads (groupNo,groupName,
groupNameNormalized,listNo,displayName,displayNameNormalized,id). OCR can't
reliably read emoji/icon prefixes, so displayName here is an approximation
with them stripped -- that's fine, because no Graph access is needed to
produce this file: state.py's own loader matches it against the live list
enumeration on the next run *ignoring* those prefixes, then adopts the live
list's exact name (emoji included) for anything it displays. The *Normalized
columns are a stripped-down form of groupName/displayName (no emoji/symbol
prefix) kept for convenience elsewhere; they aren't used for the Graph match
itself.

This is a heuristic, not a parser -- dark-theme UI icons routinely get
misread by OCR as short garbage tokens or get glued onto the front of the
real word, and the column layout has to be inferred from pixel geometry
rather than known coordinates. ALWAYS review the printed tree against the
screenshot before trusting the CSV; --dry-run prints without writing, and
rerunning after a fresh screenshot preserves any id already resolved in the
existing file.

Usage:
    .venv/bin/python screenshot_to_group_config.py [image.png] [--dry-run] [--out FILE]
"""
import argparse
import csv
import os
import re
import sys

import pytesseract
from PIL import Image, ImageOps

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_IMAGE = os.path.join(BASE_DIR, "groups_and_lists_screenshot.png")
DEFAULT_OUT = os.path.join(BASE_DIR, "group_to_list.csv")

OCR_SCALE = 3  # upscaling before OCR measurably improves accuracy on small UI text


def _find_column_boundaries(img: Image.Image):
    """Locate the vertical divider(s) between side-by-side columns.

    A real divider is a thin line that's (a) nearly constant top-to-bottom
    (unlike a column of text/icons, which varies row to row) and (b) a
    distinctly different shade from the panel's dominant background color.
    Returns x-boundaries [left_edge, div1, div2, ..., right_edge].
    """
    arr = img.convert("L")
    w, h = arr.size
    px = list(arr.getdata())  # row-major

    def col(x):
        return px[x::w]

    col_std = []
    for x in range(w):
        c = col(x)
        mean = sum(c) / h
        col_std.append((sum((v - mean) ** 2 for v in c) / h) ** 0.5)
    content = [x for x in range(w) if col_std[x] > 3]
    if not content:
        return [0, w]
    x0, x1 = min(content), max(content) + 1

    # Dominant background shade within the content area (mode, bucketed).
    from collections import Counter
    buckets = Counter()
    for x in range(x0, x1):
        for v in col(x):
            buckets[v] += 1
    bg_val = buckets.most_common(1)[0][0]

    dividers = []
    for x in range(x0, x1):
        c = col(x)
        row_diff = sum(abs(c[i] - c[i - 1]) for i in range(1, h)) / (h - 1)
        mean = sum(c) / h
        if row_diff < 2.0 and abs(mean - bg_val) > 40:
            dividers.append(x)

    # Merge adjacent divider pixels into bands, keep their midpoint.
    boundaries = [x0]
    band = []
    for x in dividers:
        if band and x - band[-1] > 2:
            boundaries.append(sum(band) // len(band))
            band = []
        band.append(x)
    if band:
        boundaries.append(sum(band) // len(band))
    boundaries.append(x1)
    return boundaries


def _ocr_column_lines(crop: Image.Image):
    """OCR one already-isolated column and return its rows as word-box lists.

    Preprocessing inverts + thresholds (this UI is light-on-dark; Tesseract
    wants dark-on-light) before upscaling. Each returned row is the list of
    word boxes Tesseract grouped onto one physical text line, in top-to-bottom
    order -- reliable here because, unlike the full image, this crop holds
    only one column, so there's no risk of two side-by-side rows merging.
    """
    gray = crop.convert("L")
    inverted = ImageOps.invert(gray)
    bw = inverted.point(lambda p: 255 if p > 110 else 0)
    big = bw.resize((bw.width * OCR_SCALE, bw.height * OCR_SCALE), Image.LANCZOS)
    data = pytesseract.image_to_data(big, output_type=pytesseract.Output.DICT, config="--psm 6")

    lines = {}
    for i, text in enumerate(data["text"]):
        text = text.strip()
        if not text:
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        lines.setdefault(key, []).append({
            "text": text,
            "left": data["left"][i] / OCR_SCALE,
            "top": data["top"][i] / OCR_SCALE,
            "width": data["width"][i] / OCR_SCALE,
        })
    return sorted(lines.values(), key=lambda words: min(w["top"] for w in words))


# A real display name starts with a capitalized word ("Op[erational]"), an
# all-caps acronym of 3+ letters ("OBI", "DIY"), or occasionally a lowercase
# run of 3+ letters -- short enough runs, or anything not matching at all,
# are the OCR's misreading of a decorative icon glyph.
_WORD_START = re.compile(r"[A-Z][a-z]|[A-Z]{3,}|[a-z]{3,}")


def _clean_token(tok: str):
    """Find where real text begins in a token, discarding a glued-on icon prefix.

    Returns (start_char_index, cleaned_text), or None if nothing in the token
    looks like real content at all. The start index lets callers translate a
    glued icon+word token's pixel box into where the *word* actually starts.
    """
    m = _WORD_START.search(tok)
    if not m or m.start() > 4:  # a match deep inside the token is coincidence, not a word
        return None
    remainder = tok[m.start():]
    # A bare two-letter match that's the *entire* rest of the token ("Wi") is
    # exactly what a misread icon glyph looks like -- a real abbreviation this
    # short still carries something else, like a trailing colon ("Do:").
    if len(remainder) == 2 and not remainder[-1] in ":|/-":
        return None
    return m.start(), remainder


def _row_text(row_words):
    """Join one OCR row into a display name: drop the leading icon glyph(s)
    and a trailing count badge / expand-chevron misread, keep everything
    else (including a literal "|" or ":" inside the name) verbatim."""
    row_words = sorted(row_words, key=lambda w: w["left"])
    # Trailing count badges ("12", "125") and chevron-icon misreads (short,
    # 1-2 chars) both show up as one final stray token -- strip while present.
    while row_words and (row_words[-1]["text"].isdigit() or len(row_words[-1]["text"]) <= 2):
        row_words = row_words[:-1]

    cleaned, started = [], False
    for w in row_words:
        if not started:
            c = _clean_token(w["text"])
            if c is None:
                continue  # still skipping a leading icon glyph
            cleaned.append(c[1])
            started = True
        else:
            cleaned.append(w["text"])
    return " ".join(cleaned).strip()


def _max_gap_split(values):
    """Two-cluster a set of numbers by the single largest gap; return the
    threshold separating the low cluster from the high one."""
    uniq = sorted(set(values))
    if len(uniq) < 2:
        return uniq[0] - 1 if uniq else -1
    gaps = [(uniq[i + 1] - uniq[i], uniq[i]) for i in range(len(uniq) - 1)]
    _, threshold = max(gaps)
    return threshold


def _content_start_x(row_words):
    """Where the real word visually starts, in pixels -- for indentation only.

    Returns (x, confident). When an icon glyph is its own separate OCR token,
    the real word's token left-edge is an accurate x and `confident` is True.
    When the icon is instead glued onto the front of the real word with no
    space (one merged token), there's no reliable way to know how many of
    that token's pixels belong to the icon vs. the word -- an icon glyph is
    typically much wider than a text character, so a naive per-character
    fraction of the box badly underestimates it. Rather than guess, this
    case is reported as `confident=False`; the caller falls back to the
    neighboring rows' level instead of trusting the pixel position.
    """
    row_words = sorted(row_words, key=lambda w: w["left"])
    for w in row_words:
        c = _clean_token(w["text"])
        if c is None:
            continue
        start_char, _ = c
        return w["left"], start_char == 0
    return (row_words[0]["left"], True) if row_words else (0.0, True)


# A lowercase letter immediately followed by an uppercase one with no space
# between them ("sErrands") is what a merged icon+word token looks like when
# the icon-stripping heuristic keeps a stray letter or two too many.
_SUSPECT_MERGE = re.compile(r"[a-z][A-Z]")


def extract_rows(image_path: str):
    """OCR the screenshot and return [(indent_level, display_name)] in reading
    order: column by column, left to right, top to bottom within each column --
    i.e. as the one long logical list the sidebar actually represents.
    """
    img = Image.open(image_path)
    boundaries = _find_column_boundaries(img)
    print(f"[Screenshot] Detected {len(boundaries) - 1} column(s) at x={boundaries}")

    flat = []  # (indent_relative_to_its_column, confident, display_name), column-major order
    for i in range(len(boundaries) - 1):
        crop = img.crop((boundaries[i], 0, boundaries[i + 1], img.height))
        lines = _ocr_column_lines(crop)
        resolved = []
        for words in lines:
            text = _row_text(words)
            if not text:
                continue
            x, confident = _content_start_x(words)
            resolved.append((x, confident, text))
        if not resolved:
            continue
        col_min_x = min(x for x, _, _ in resolved)
        flat.extend((x - col_min_x, confident, text) for x, confident, text in resolved)

    if not flat:
        return []
    # Classify by indentation only among rows we could actually measure --
    # an icon glued onto the text (see _content_start_x) skews the pixel
    # position unpredictably and would corrupt the two-cluster split.
    confident_indents = [indent for indent, confident, _ in flat if confident]
    threshold = _max_gap_split(confident_indents)

    levels = []
    prev_level = "list"  # a stray ambiguous row before anything else defaults to list
    for indent, confident, text in flat:
        level = ("group" if indent <= threshold else "list") if confident else prev_level
        levels.append((level, text))
        prev_level = level
    return levels


def _norm(name: str) -> str:
    return re.sub(r"^[^\w]+", "", name or "").strip().lower()


# Some lists render at the header/group indentation level in the native UI
# despite being an ordinary list, not a group -- To-Do has no group of its
# own for a personal inbox list like "Capture", so it shows up with nothing
# indented under it, indistinguishable at the pixel level from an empty
# group. Rehome them under the given group by normalized name instead of
# silently losing them (a childless group contributes no CSV rows at all).
SPECIAL_LIST_OVERRIDES = {
    "capture": "Planning",
}


def build_csv_rows(levels):
    """Turn [(level, name)] into group_to_list.csv rows, dropping any list-level
    rows before the first group header (nothing to attach them to). A
    childless group-level row (nothing indented under it before the next
    group, or before the end) is checked against SPECIAL_LIST_OVERRIDES and,
    if matched, becomes a list row under the override's target group instead
    of vanishing."""
    rows = []
    group_no = -1
    group_name = None
    list_no = 0
    for i, (level, name) in enumerate(levels):
        childless_group = (
            level == "group" and (i + 1 >= len(levels) or levels[i + 1][0] == "group")
        )
        override_target = SPECIAL_LIST_OVERRIDES.get(_norm(name)) if childless_group else None
        if override_target:
            # groupNo is resolved below, once every group header has been seen --
            # the override's target may not have appeared yet at this point.
            rows.append({"groupNo": None, "groupName": override_target,
                         "listNo": -1, "displayName": name, "id": ""})
            print(f"[Screenshot] {name!r} has no children in the screenshot -- "
                  f"modeled as a list under {override_target!r} (special case)")
            continue
        if level == "group":
            group_no += 1
            group_name = name
            list_no = 0
        elif group_name is not None:
            rows.append({"groupNo": group_no, "groupName": group_name,
                         "listNo": list_no, "displayName": name, "id": ""})
            list_no += 1

    group_nos = {r["groupName"]: r["groupNo"] for r in rows if r["groupNo"] is not None}
    for r in rows:
        if r["groupNo"] is None:
            if r["groupName"] not in group_nos:
                print(f"[Screenshot] WARNING: override target {r['groupName']!r} for "
                      f"{r['displayName']!r} doesn't exist as a group in this screenshot")
            r["groupNo"] = group_nos.get(r["groupName"], 999)

    for r in rows:
        r["groupNameNormalized"] = _norm(r["groupName"])
        r["displayNameNormalized"] = _norm(r["displayName"])
    return rows


def merge_existing_ids(rows, existing_path):
    """Carry over an already-resolved Graph id for any list whose (normalized)
    name is unchanged, so a screenshot refresh doesn't lose prior backfills."""
    if not os.path.exists(existing_path):
        return rows
    with open(existing_path, newline="") as f:
        old = {_norm(r.get("displayName", "")): (r.get("id") or "").strip()
               for r in csv.DictReader(f)}
    carried = 0
    for r in rows:
        old_id = old.get(_norm(r["displayName"]))
        if old_id:
            r["id"] = old_id
            carried += 1
    if carried:
        print(f"[Screenshot] Carried over {carried} previously-resolved id(s) from {os.path.basename(existing_path)}")
    return rows


def print_tree(rows):
    print("\nExtracted structure (review this against the screenshot):\n")
    current = None
    flagged = 0
    for r in rows:
        if r["groupName"] != current:
            current = r["groupName"]
            print(f"  [{r['groupNo']}] {current}")
        name = r["displayName"]
        if not name.strip():
            flag = "  <-- EMPTY NAME, likely a misread"
        elif _SUSPECT_MERGE.search(name):
            flag = "  <-- CHECK: looks like an icon glyph merged into the text"
        elif r["listNo"] == -1:
            flag = "  <-- special-cased here (rendered as a childless group in the screenshot)"
        else:
            flag = ""
        flagged += bool(flag)
        print(f"        {r['listNo']:>2}  {name}{flag}")
    print(f"\n{len(rows)} list(s) across {len({r['groupName'] for r in rows})} group(s).")
    if flagged:
        print(f"{flagged} row(s) flagged above for manual review -- check them against the screenshot.")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image", nargs="?", default=DEFAULT_IMAGE,
                    help=f"screenshot to convert (default: {os.path.basename(DEFAULT_IMAGE)})")
    ap.add_argument("-o", "--out", default=DEFAULT_OUT,
                    help=f"output CSV path (default: {os.path.basename(DEFAULT_OUT)})")
    ap.add_argument("--dry-run", action="store_true", help="print the extracted tree, don't write")
    args = ap.parse_args()

    if not os.path.exists(args.image):
        sys.exit(f"No such image: {args.image}")

    levels = extract_rows(args.image)
    rows = build_csv_rows(levels)
    if not rows:
        sys.exit("No group/list structure recognized -- check the image and try again.")
    rows = merge_existing_ids(rows, args.out)
    print_tree(rows)

    if args.dry_run:
        print("\n[Screenshot] --dry-run: not writing. Re-run without it once this looks right.")
        return

    with open(args.out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["groupNo", "groupName", "groupNameNormalized",
                                          "listNo", "displayName", "displayNameNormalized", "id"])
        w.writeheader()
        w.writerows(rows)
    print(f"\n[Screenshot] Wrote {args.out}")


if __name__ == "__main__":
    main()
