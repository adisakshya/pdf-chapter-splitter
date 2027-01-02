#!/usr/bin/env python3
"""Split a book PDF into chapter-sized (or fixed-size) chunks for NotebookLM."""

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError


def load_reader(path):
    p = Path(path)
    if not p.exists():
        print(f"Error: input file not found: {path}", file=sys.stderr)
        sys.exit(1)

    try:
        reader = PdfReader(str(p))
    except PdfReadError as e:
        print(f"Error: could not read PDF '{path}': {e}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"Error: could not open '{path}': {e}", file=sys.stderr)
        sys.exit(1)

    if reader.is_encrypted:
        try:
            result = reader.decrypt("")
        except Exception:
            result = 0
        if not result:
            stem = p.stem
            print(
                f"Error: '{path}' is encrypted and could not be opened with an "
                f"empty password. Try decrypting it first, e.g.:\n"
                f"  qpdf --decrypt {path} {stem}_decrypted.pdf",
                file=sys.stderr,
            )
            sys.exit(1)

    try:
        num_pages = len(reader.pages)
    except Exception as e:
        print(f"Error: could not read pages from '{path}': {e}", file=sys.stderr)
        sys.exit(1)

    if num_pages == 0:
        print(f"Error: '{path}' has zero pages.", file=sys.stderr)
        sys.exit(1)

    return reader, num_pages


def _walk_outline(items, depth, level, reader, out):
    for item in items:
        if isinstance(item, list):
            # A list immediately following an item is that item's children,
            # one level deeper.
            _walk_outline(item, depth + 1, level, reader, out)
            continue
        if depth == level:
            try:
                page_num = reader.get_destination_page_number(item)
            except Exception:
                continue
            title = item.title if item.title else "Untitled"
            out.append((page_num, title))


def get_chapters_from_outline(reader, level, num_pages):
    try:
        outline = reader.outline
    except Exception:
        outline = None

    if not outline:
        return None

    entries = []
    _walk_outline(outline, 1, level, reader, entries)

    if not entries:
        return None

    entries.sort(key=lambda x: x[0])

    deduped = []
    seen_pages = set()
    for page_num, title in entries:
        if page_num in seen_pages:
            continue
        seen_pages.add(page_num)
        deduped.append((page_num, title))

    chapters = []
    for i, (page_num, title) in enumerate(deduped):
        start = page_num
        end = deduped[i + 1][0] if i + 1 < len(deduped) else num_pages
        if end <= start:
            continue
        chapters.append({"title": title, "start": start, "end": end})

    return chapters if chapters else None


def group_chapters(chapters, target_pages):
    if not chapters:
        return []

    groups = []
    current = None
    current_titles = []

    for ch in chapters:
        ch_pages = ch["end"] - ch["start"]

        if current is None:
            current = {"start": ch["start"], "end": ch["end"]}
            current_titles = [ch["title"]]
        else:
            current_pages = current["end"] - current["start"]
            if current_pages >= target_pages / 2 and ch_pages >= target_pages:
                groups.append(_finalize_group(current, current_titles))
                current = {"start": ch["start"], "end": ch["end"]}
                current_titles = [ch["title"]]
            else:
                current["end"] = ch["end"]
                current_titles.append(ch["title"])

        current_pages = current["end"] - current["start"]
        if current_pages >= target_pages:
            groups.append(_finalize_group(current, current_titles))
            current = None
            current_titles = []

    if current is not None:
        groups.append(_finalize_group(current, current_titles))

    # Fold a too-small trailing group into the previous one rather than
    # leaving a tiny leftover file. Only applies to the final group.
    if len(groups) >= 2:
        last = groups[-1]
        last_pages = last["end"] - last["start"]
        if last_pages < target_pages / 2:
            prev = groups[-2]
            merged_title = f"{prev['title']}_to_{last['title']}"
            prev["end"] = last["end"]
            prev["title"] = merged_title
            groups.pop()

    return groups


def _finalize_group(current, titles):
    title = titles[0] if len(titles) == 1 else f"{titles[0]}_to_{titles[-1]}"
    return {"title": title, "start": current["start"], "end": current["end"]}


def get_chapters_fixed(num_pages, fixed_n):
    if fixed_n <= 0:
        raise ValueError(f"fixed_n must be a positive integer, got {fixed_n}")

    chapters = []
    start = 0
    while start < num_pages:
        end = min(start + fixed_n, num_pages)
        chapters.append({"title": f"pages_{start + 1}-{end}", "start": start, "end": end})
        start = end
    return chapters


def slugify(title, max_len=60):
    if title is None:
        title = ""
    cleaned = re.sub(r"[^\w\s-]", "", title, flags=re.UNICODE)
    cleaned = re.sub(r"\s+", "_", cleaned.strip())
    cleaned = cleaned.strip("_")
    cleaned = cleaned[:max_len].strip("_")
    return cleaned if cleaned else "untitled"


MANIFEST_NAME = ".pdf-chapter-splitter-manifest.json"
_MANIFEST_VERSION = 1


class OutputCollisionError(Exception):
    """Raised when writing would touch something this tool does not own."""


class OutputRecoveryError(Exception):
    """Raised when a failed write could not be fully rolled back.

    The previous output is NOT guaranteed to be intact. The staging folder
    holding the only remaining copies is kept and named in the message."""


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _check_manifest_slot(out_path):
    """Refuse to touch a manifest path this tool cannot prove it wrote.

    An absent manifest is fine. An existing one must be a regular file (not a
    symlink) in this tool's format; anything else (user file that happens to
    have the reserved name, corrupt JSON, wrong version, a directory, a
    dangling link) is user-owned, so the run stops before any write."""
    manifest = out_path / MANIFEST_NAME
    if not os.path.lexists(manifest):
        return
    problem = None
    if manifest.is_symlink() or not manifest.is_file():
        problem = "is a symlink or not a regular file"
    else:
        try:
            data = json.loads(manifest.read_text())
            if (not isinstance(data, dict) or data.get("version") != _MANIFEST_VERSION
                    or not isinstance(data.get("files"), dict)):
                problem = "is not in this tool's manifest format"
        except (OSError, ValueError):
            problem = "is unreadable or not valid JSON"
    if problem:
        raise OutputCollisionError(
            f"refusing to overwrite {manifest}: it {problem}, so it is treated as yours, "
            f"not this tool's. Move or delete it (or choose a different --out) and re-run."
        )


def _load_owned(out_path):
    """Return {filename: sha256} for files the manifest proves this tool wrote
    and that are still unmodified regular files. Anything else (no manifest,
    corrupt manifest, symlinks, edited files, names with path parts) is
    user-owned and absent from the result."""
    manifest = out_path / MANIFEST_NAME
    if manifest.is_symlink() or not manifest.is_file():
        return {}
    try:
        data = json.loads(manifest.read_text())
        entries = data["files"]
        if not isinstance(entries, dict):
            return {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    owned = {}
    for name, digest in entries.items():
        if not isinstance(name, str) or not isinstance(digest, str):
            continue
        if name != Path(name).name or name in ("", ".", "..") or name == MANIFEST_NAME:
            continue
        p = out_path / name
        if p.is_symlink() or not p.is_file():
            continue
        try:
            if _sha256(p) == digest:
                owned[name] = digest
        except OSError:
            continue
    return owned


def write_chunks(reader, chunks, out_dir):
    """Write one PDF per chunk into out_dir, safely (GH #4).

    * Ownership is explicit: a manifest lists exactly the files a previous run
      wrote (with checksums). Only those, still unmodified, are ever replaced
      or removed. Files matching the naming pattern but not in the manifest
      (including output of older versions) are treated as the user's.
    * A planned output name that already exists and is not verified-owned
      (including symlinks, dangling ones too) aborts the run before anything
      is written, with a diagnostic.
    * New output is staged in a temporary folder and only moved into place
      once every chunk was written; on any error the previous output is
      restored and the staging area removed.
    """
    out_path = Path(out_dir)
    if out_path.is_symlink():
        raise OutputCollisionError(f"output directory {out_path} is a symlink; refusing to write through it")
    if out_path.exists() and not out_path.is_dir():
        raise OutputCollisionError(f"output path {out_path} exists and is not a directory")

    width = len(str(len(chunks)))
    plan = []
    for i, chunk in enumerate(chunks, start=1):
        filename = f"{str(i).zfill(width)}_{slugify(chunk['title'])}.pdf"
        plan.append((filename, chunk))
    names = [n for n, _ in plan]
    if len(set(names)) != len(names):
        raise OutputCollisionError("planned output filenames are not unique")
    if MANIFEST_NAME in names:
        raise OutputCollisionError("planned output name clashes with the manifest")

    if out_path.is_dir():
        _check_manifest_slot(out_path)
    owned = _load_owned(out_path) if out_path.is_dir() else {}

    collisions = [n for n in names if os.path.lexists(out_path / n) and n not in owned]
    if collisions:
        listing = ", ".join(sorted(collisions))
        raise OutputCollisionError(
            f"refusing to overwrite files this tool did not create in {out_path}: {listing}. "
            f"Move or delete them (or choose a different --out) and re-run."
        )

    out_path.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=out_path))
    backup = staging / "backup"
    new_dir = staging / "new"
    committed = []   # final paths of newly placed files
    backed_up = []   # (final path, backup path) of owned files moved aside
    keep_staging = False
    try:
        new_dir.mkdir()
        backup.mkdir()
        digests = {}
        for filename, chunk in plan:
            writer = PdfWriter()
            for page_idx in range(chunk["start"], chunk["end"]):
                writer.add_page(reader.pages[page_idx])
            staged = new_dir / filename
            with open(staged, "wb") as f:
                writer.write(f)
            digests[filename] = _sha256(staged)

        # Commit: move verified-owned old files aside, then move new files in.
        for old in owned:
            src = out_path / old
            dst = backup / old
            os.replace(src, dst)
            backed_up.append((src, dst))
        for filename, _ in plan:
            final = out_path / filename
            if os.path.lexists(final):
                raise OutputCollisionError(f"{final} appeared during the run; aborting")
            os.replace(new_dir / filename, final)
            committed.append(final)

        manifest_tmp = staging / "manifest.json"
        manifest_tmp.write_text(json.dumps({"version": _MANIFEST_VERSION, "files": digests}, indent=2))
        os.replace(manifest_tmp, out_path / MANIFEST_NAME)
    except BaseException as exc:
        problems = []
        for final in committed:
            try:
                os.unlink(final)
            except OSError as e:
                problems.append(f"could not remove new file {final}: {e}")
        for src, dst in backed_up:
            try:
                os.replace(dst, src)
            except OSError as e:
                problems.append(f"could not restore {src} from {dst}: {e}")
        if problems:
            # Never delete the staging area: it may hold the only copy of the
            # previous output. Report where it is and what failed.
            keep_staging = True
            raise OutputRecoveryError(
                f"write failed ({exc!r}) and rollback was INCOMPLETE. Previous output may be "
                f"missing from {out_path}. Recoverable copies are kept in {staging} "
                f"(old files in {backup}). Problems: " + "; ".join(problems)
                + ". Copy the files back manually, then delete the staging folder."
            ) from exc
        raise
    finally:
        if not keep_staging:
            shutil.rmtree(staging, ignore_errors=True)

    written = []
    for filename, chunk in plan:
        file_path = out_path / filename
        print(f"Wrote {file_path} ({chunk['end'] - chunk['start']} pages)")
        written.append(file_path)
    return written


def print_plan(chapters, num_pages):
    print(f"{'Idx':>4}  {'Pages':>15}  {'Count':>6}  Title")
    total_pages_covered = 0
    for i, ch in enumerate(chapters, start=1):
        page_count = ch["end"] - ch["start"]
        total_pages_covered += page_count
        page_range = f"{ch['start'] + 1}-{ch['end']}"
        print(f"{i:>4}  {page_range:>15}  {page_count:>6}  {ch['title']}")
    print(f"\nTotal chunks: {len(chapters)}, total pages covered: {total_pages_covered}")


def build_arg_parser():
    parser = argparse.ArgumentParser(
        description="Split a book PDF into smaller PDFs sized for NotebookLM sources."
    )
    parser.add_argument("input", help="Path to the source PDF.")
    parser.add_argument("--level", type=int, default=1, help="Outline depth to split at (default 1).")
    parser.add_argument(
        "--target-pages", type=int, default=None,
        help="Grouping mode: merge consecutive chapters until each group is at least N pages.",
    )
    parser.add_argument(
        "--fixed", type=int, default=None,
        help="Fallback mode: ignore the outline and split every N pages.",
    )
    parser.add_argument("--out", type=str, default="./chunks", help="Base output directory (default ./chunks).")
    parser.add_argument("--list", action="store_true", help="Print the plan and exit without writing files.")
    return parser


def main():
    parser = build_arg_parser()
    args = parser.parse_args()

    if args.fixed is not None and args.fixed <= 0:
        print(f"Error: --fixed must be a positive integer, got {args.fixed}.", file=sys.stderr)
        sys.exit(1)
    if args.target_pages is not None and args.target_pages <= 0:
        print(f"Error: --target-pages must be a positive integer, got {args.target_pages}.", file=sys.stderr)
        sys.exit(1)

    input_path = Path(args.input)
    reader, num_pages = load_reader(args.input)
    print(f"Loaded {input_path.name}: {num_pages} pages")

    if args.fixed is not None:
        chapters = get_chapters_fixed(num_pages, args.fixed)
    else:
        chapters = get_chapters_from_outline(reader, args.level, num_pages)
        if chapters is None:
            if args.target_pages is not None:
                chapters = get_chapters_fixed(num_pages, args.target_pages)
            else:
                print(
                    f"Error: no usable outline found at --level {args.level}. "
                    f"Try a different --level (e.g. --level {args.level + 1}), "
                    f"or use --fixed N / --target-pages N to split without an outline.",
                    file=sys.stderr,
                )
                sys.exit(1)
        elif args.target_pages is not None:
            chapters = group_chapters(chapters, args.target_pages)

    print_plan(chapters, num_pages)

    if args.list:
        return

    out_dir = Path(args.out) / input_path.stem
    print(f"\nOutput directory: {out_dir}")
    try:
        write_chunks(reader, chapters, out_dir)
    except (OutputCollisionError, OutputRecoveryError) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
