# CLAUDE.md

Guidance for agents working on this repo.

## Commands

```
pip install pypdf --break-system-packages   # runtime dep
pip install pytest --break-system-packages  # test dep
python -m pytest tests/                     # run tests
python split_book.py <input.pdf> --list     # preview a plan, no writes
```

If pytest throws `INTERNALERROR` mentioning `pytest_metadata` /
`AttributeError: 'NoneType' object has no attribute 'startswith'`, that's a
broken `pytest-metadata` plugin in the environment, not the code — `pytest.ini`
already sets `addopts = -p no:metadata` to work around it.

## Pipeline architecture

`split_book.py` is structured as pure functions operating on
`{"title", "start", "end"}` dicts (0-based, half-open `[start, end)` page
ranges), wired together by `main()`:

1. `load_reader(path)` — open the PDF, handle missing/corrupt/encrypted/
   zero-page files, return `(reader, num_pages)`.
2. `get_chapters_from_outline(reader, level, num_pages)` — walk the PDF
   outline, collect entries at the requested depth, return a chapter list or
   `None` if nothing usable was found at that depth.
3. `group_chapters(chapters, target_pages)` — used only with `--target-pages`;
   merges consecutive chapters into larger groups.
4. `get_chapters_fixed(num_pages, fixed_n)` — fixed-size windows, used for
   `--fixed` or as the fallback when there's no usable outline.
5. `write_chunks(reader, chunks, out_dir)` — write one PDF per chunk.

Keeping steps 2-4 as pure functions over plain dicts (no PDF objects) is what
makes them unit-testable without building real PDF fixtures — see
`tests/test_split_book.py`.

## Non-obvious behaviors (don't rediscover these by re-reading the code)

- **Outline depth is 1-based and often multi-level.** Top-level bookmarks are
  depth 1 (the `--level` default). A book's level 1 might be a handful of
  huge "Parts" while level 2 is the real chapter list — this is why `--level`
  is user-configurable and why `--list` should always be checked before a
  real split, at more than one level if the first one looks off (very few
  entries, or wildly uneven sizes).
- **Front-matter page gaps are expected, not a bug.** Pages before the first
  bookmark (cover, title page, TOC, preface) are legitimately uncovered by
  any chapter and are simply excluded from the output. Total pages across
  written chunks will be less than the source's page count by exactly this
  amount — don't try to patch it into the first chapter.
- **`group_chapters` is deliberately not greedy accumulation.** Naive greedy
  merging (keep adding chapters to the current group until it hits
  `target_pages`) produces a specific bug: a chapter that's already a
  reasonable size (e.g. 50 pages against a 60-page target) gets needlessly
  merged into whatever comes next, even when the next chapter is already big
  enough to stand alone (e.g. 80 pages) — producing a bloated 130-page file
  when two well-sized files were correct. The fix: before merging the next
  chapter `ch` into the in-progress `current` group, only do it if `current`
  actually needs it — i.e. skip the merge (close `current` as its own group
  instead) when `current` is already at least half of `target_pages` AND
  `ch` alone already meets `target_pages`. Also, a trailing group that ends
  up under half of `target_pages` gets folded into the previous group rather
  than left as a tiny leftover file — this rule applies only to the very
  last group, not mid-list groups (those are already handled by the rule
  above).
- **`--fixed` bypasses outline detection entirely**, even if a usable outline
  exists — it's an explicit "ignore chapters" escape hatch.
- **Duplicate bookmarks on the same page** (common when a book has both a
  numbered heading and a running-head bookmark landing on the same page) are
  deduplicated, keeping only the first one seen after sorting by page.
- **Encrypted PDFs** are handled transparently when they use an empty owner
  password (common for ebook exports) via `reader.decrypt("")`. A real
  password fails with a message suggesting `qpdf --decrypt`.
- **Ownership of output files is manifest-based** (`write_chunks`): never infer
  ownership from a filename pattern; refuse collisions (incl. symlinks), stage
  then commit with rollback. See README "Re-splitting".
- **Output path convention**: `--out` is a *base* directory; actual files go
  into `<out>/<input-stem>/` so multiple books can share one `--out` without
  filename collisions.

## Manual validation

Because pure-logic and outline tests use small synthetic PDFs, there's no
substitute for running the tool against a large multi-hundred-page real book
with a real outline before trusting a change to the grouping/outline logic:
1. `--list` at `--level 1`, then `--level 2` if level 1 looks too coarse.
2. A real `--target-pages` run — spot check a few output files open and have
   non-empty extracted text, chunk sizes are sane (no 2-page or 400-page
   outliers), and total pages across chunks equals the source's page count
   minus any pre-first-bookmark front matter.

Note: this sandbox's network egress is restricted to an allowlist (pypi, npm,
etc.) and does not include general web hosts, so a real downloaded book PDF
was not available when this tool was built. A large (~400 page) synthetic
book was generated locally with `reportlab` — nested Parts/Chapters outline,
uneven chapter lengths, real extractable text per page, unbookmarked front
matter — and used to run the manual validation pass in step 1-2 above instead
of a real book file. If a real book PDF becomes available, prefer it.
