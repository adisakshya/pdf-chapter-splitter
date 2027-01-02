# pdf-chapter-splitter

A command-line tool that splits a book PDF into smaller PDFs sized for
uploading as separate sources to [NotebookLM](https://notebooklm.google.com/)
(or any tool with per-file size/count limits). It uses the PDF's own outline
(bookmarks) to split at chapter boundaries where possible.

## Install

```
pip install pypdf --break-system-packages
```

## Usage

```
python split_book.py <input.pdf> [--level N] [--target-pages N] [--fixed N] [--out DIR] [--list]
```

### Modes

**Outline mode (default)** — split at each chapter/bookmark found at a given
outline depth:

```
python split_book.py book.pdf --level 1
```

**Grouping mode** — detect chapters from the outline, then merge consecutive
chapters into larger files until each is at least `--target-pages` pages
(never splits a chapter across files):

```
python split_book.py book.pdf --level 2 --target-pages 60
```

**Fixed-size mode** — ignore the outline entirely and split every N pages:

```
python split_book.py book.pdf --fixed 50
```

### Recommended workflow: `--list` first

Always start with `--list` to preview the plan (chapter titles, page ranges,
page counts) without writing any files:

```
python split_book.py book.pdf --level 1 --list
```

Outlines commonly have multiple usable depths — e.g. `--level 1` might show
only a handful of huge "Part" entries, while `--level 2` reveals the real
~30-40 chapters. Check a couple of `--level` values with `--list` before
committing to a real split. If the PDF has no usable outline at any level,
fall back to `--fixed N` or pair a shallow outline level with
`--target-pages N`.

### Output layout

Files are written to `<out>/<input-stem>/`, e.g.:

```
chunks/
  resnick-halliday/
    01_Chapter_1_Measurement.pdf
    02_Chapter_2_Motion_Along_a_Straight_Line.pdf
    ...
```

This per-book subfolder (under a shared `--out` base directory, default
`./chunks`) lets you split multiple books into the same output location
without filename collisions.

### Re-splitting and what the tool will touch (GH #4)

Each run records exactly which files it wrote, with checksums, in
`.pdf-chapter-splitter-manifest.json` inside the book's output folder.

- Only files listed there **and still unmodified** are replaced or removed on a
  re-split (so stale chunks from a different plan are cleaned up). Everything
  else in the folder, including PDFs that merely look like chunk names, is
  yours and is left alone.
- If a new chunk would land on a name that exists but is not verified as the
  tool's own (including symlinks, even dangling ones, and output from older
  versions that had no manifest), the run stops before writing anything and
  lists the files. Move or delete them, or use another `--out`.
- New chunks are staged in a hidden temporary folder and moved in only after
  all of them were written. If anything fails, the previous output is
  restored and the staging folder removed.
- Legacy folders (no manifest) are never cleaned automatically: delete the old
  chunks yourself once, then re-run.
- A symlinked output folder is refused.
- If a file or link named `.pdf-chapter-splitter-manifest.json` already exists
  but is not a valid manifest written by this tool (your own file, corrupt
  JSON, a symlink, a folder), it is treated as yours: the run stops before
  writing anything and the file is left byte for byte as it was.
- If a write fails **and** restoring the previous output also fails, the tool
  does not claim success and does not delete the backup. It exits with an
  error naming the restore problems and the hidden `.staging-*` folder inside
  the output folder; the previous files are in its `backup/` subfolder. Copy
  them back by hand, then delete the `.staging-*` folder.

## Tests

```
python -m pytest tests/
```
