import subprocess
import sys
from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import split_book as sb


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_chapters(sizes, prefix="ch"):
    """Build a chapter list from a list of page counts, 0-based half-open ranges."""
    chapters = []
    start = 0
    for i, size in enumerate(sizes, start=1):
        end = start + size
        chapters.append({"title": f"{prefix}{i}", "start": start, "end": end})
        start = end
    return chapters


def make_pdf(path, num_pages, width_base=100, add_text=False):
    """Build a synthetic PDF where page i has mediabox width = width_base + i."""
    writer = PdfWriter()
    for i in range(num_pages):
        page = writer.add_blank_page(width=width_base + i, height=200)
        if add_text:
            # Not all pypdf versions support easy text insertion on blank
            # pages without reportlab; mediabox fingerprinting is sufficient
            # for our correctness checks.
            pass
    with open(path, "wb") as f:
        writer.write(f)
    return path


def make_pdf_with_outline(path, chapters_spec, num_pages):
    """chapters_spec: list of (title, start_page, level) - level 0 = top-level.

    Builds a PDF with num_pages blank pages and an outline with nested
    entries according to chapters_spec, honoring nesting via `parent`.
    """
    writer = PdfWriter()
    for i in range(num_pages):
        writer.add_blank_page(width=100 + i, height=200)

    parents_by_level = {}
    for title, page_num, level in chapters_spec:
        parent = parents_by_level.get(level - 1) if level > 0 else None
        node = writer.add_outline_item(title, page_num, parent=parent)
        parents_by_level[level] = node

    with open(path, "wb") as f:
        writer.write(f)
    return path


# ---------------------------------------------------------------------------
# slugify
# ---------------------------------------------------------------------------

class TestSlugify:
    def test_basic(self):
        assert sb.slugify("Chapter One: The Beginning") == "Chapter_One_The_Beginning"

    def test_collapses_whitespace(self):
        assert sb.slugify("a   b\tc") == "a_b_c"

    def test_strips_punctuation(self):
        assert sb.slugify("Hello, World!") == "Hello_World"

    def test_strips_leading_trailing_underscores(self):
        assert sb.slugify("  ***weird***  ") == "weird"

    def test_max_len(self):
        result = sb.slugify("a" * 100, max_len=60)
        assert len(result) <= 60

    def test_empty_falls_back_to_untitled(self):
        assert sb.slugify("") == "untitled"

    def test_pure_punctuation_falls_back(self):
        assert sb.slugify("!!!???") == "untitled"

    def test_none_falls_back(self):
        assert sb.slugify(None) == "untitled"

    def test_hyphens_preserved(self):
        assert sb.slugify("well-known-title") == "well-known-title"


# ---------------------------------------------------------------------------
# get_chapters_fixed
# ---------------------------------------------------------------------------

class TestGetChaptersFixed:
    def test_even_division(self):
        chapters = sb.get_chapters_fixed(100, 25)
        assert len(chapters) == 4
        assert chapters[0]["start"] == 0 and chapters[0]["end"] == 25
        assert chapters[-1]["start"] == 75 and chapters[-1]["end"] == 100

    def test_uneven_division_truncates_last(self):
        chapters = sb.get_chapters_fixed(105, 25)
        assert len(chapters) == 5
        assert chapters[-1]["start"] == 100 and chapters[-1]["end"] == 105

    def test_fixed_larger_than_doc(self):
        chapters = sb.get_chapters_fixed(10, 100)
        assert len(chapters) == 1
        assert chapters[0]["start"] == 0 and chapters[0]["end"] == 10

    def test_ranges_contiguous_no_gaps(self):
        chapters = sb.get_chapters_fixed(97, 10)
        for i in range(1, len(chapters)):
            assert chapters[i]["start"] == chapters[i - 1]["end"]
        assert chapters[0]["start"] == 0
        assert chapters[-1]["end"] == 97

    def test_zero_raises(self):
        with pytest.raises(ValueError):
            sb.get_chapters_fixed(100, 0)

    def test_negative_raises(self):
        with pytest.raises(ValueError):
            sb.get_chapters_fixed(100, -10)


# ---------------------------------------------------------------------------
# group_chapters
# ---------------------------------------------------------------------------

class TestGroupChapters:
    def test_empty(self):
        assert sb.group_chapters([], 60) == []

    def test_single_chapter_under_target_stays_alone(self):
        chapters = make_chapters([30])
        groups = sb.group_chapters(chapters, 60)
        assert len(groups) == 1
        assert groups[0]["title"] == "ch1"

    def test_adequate_chapter_not_merged_into_adequate_next(self):
        # regression: 50 pages (target 60) should NOT merge with an 80-page
        # next chapter into a bloated 130-page file.
        chapters = make_chapters([50, 80])
        groups = sb.group_chapters(chapters, 60)
        assert len(groups) == 2
        assert groups[0]["end"] - groups[0]["start"] == 50
        assert groups[1]["end"] - groups[1]["start"] == 80
        assert groups[0]["title"] == "ch1"
        assert groups[1]["title"] == "ch2"

    def test_two_undersized_chapters_merge(self):
        chapters = make_chapters([30, 30])
        groups = sb.group_chapters(chapters, 60)
        assert len(groups) == 1
        assert groups[0]["end"] - groups[0]["start"] == 60
        assert groups[0]["title"] == "ch1_to_ch2"

    def test_tiny_leading_chapter_merges_forward(self):
        chapters = make_chapters([5, 80])
        groups = sb.group_chapters(chapters, 60)
        assert len(groups) == 1
        assert groups[0]["end"] - groups[0]["start"] == 85
        assert groups[0]["title"] == "ch1_to_ch2"

    def test_trailing_undersized_group_folds_into_previous(self):
        chapters = make_chapters([40, 40, 10])
        groups = sb.group_chapters(chapters, 60)
        # 40 + 40 -> 80 (closes), then 10 alone < 30 (half target) -> folds back
        assert len(groups) == 1
        assert groups[0]["end"] - groups[0]["start"] == 90

    def test_no_gaps_or_overlaps(self):
        chapters = make_chapters([12, 5, 61, 3, 40, 9, 100])
        groups = sb.group_chapters(chapters, 50)
        assert groups[0]["start"] == 0
        assert groups[-1]["end"] == sum([12, 5, 61, 3, 40, 9, 100])
        for i in range(1, len(groups)):
            assert groups[i]["start"] == groups[i - 1]["end"]

    def test_total_pages_preserved(self):
        sizes = [10, 20, 5, 70, 15, 200, 3]
        chapters = make_chapters(sizes)
        groups = sb.group_chapters(chapters, 60)
        total = sum(g["end"] - g["start"] for g in groups)
        assert total == sum(sizes)


# ---------------------------------------------------------------------------
# Outline detection (synthetic PDFs)
# ---------------------------------------------------------------------------

class TestOutlineDetection:
    def test_basic_ranges(self, tmp_path):
        path = tmp_path / "book.pdf"
        make_pdf_with_outline(
            path,
            [("Ch1", 0, 0), ("Ch2", 10, 0), ("Ch3", 25, 0)],
            num_pages=40,
        )
        reader = PdfReader(str(path))
        chapters = sb.get_chapters_from_outline(reader, level=1, num_pages=40)
        assert chapters == [
            {"title": "Ch1", "start": 0, "end": 10},
            {"title": "Ch2", "start": 10, "end": 25},
            {"title": "Ch3", "start": 25, "end": 40},
        ]

    def test_no_gaps_no_overlaps(self, tmp_path):
        path = tmp_path / "book.pdf"
        make_pdf_with_outline(
            path,
            [("Ch1", 0, 0), ("Ch2", 7, 0), ("Ch3", 15, 0), ("Ch4", 30, 0)],
            num_pages=50,
        )
        reader = PdfReader(str(path))
        chapters = sb.get_chapters_from_outline(reader, level=1, num_pages=50)
        for i in range(1, len(chapters)):
            assert chapters[i]["start"] == chapters[i - 1]["end"]
        assert chapters[-1]["end"] == 50

    def test_duplicate_bookmarks_same_page(self, tmp_path):
        path = tmp_path / "book.pdf"
        make_pdf_with_outline(
            path,
            [("Ch1", 0, 0), ("Ch1-dup", 0, 0), ("Ch2", 10, 0)],
            num_pages=20,
        )
        reader = PdfReader(str(path))
        chapters = sb.get_chapters_from_outline(reader, level=1, num_pages=20)
        assert len(chapters) == 2
        assert chapters[0]["title"] == "Ch1"

    def test_no_outline_returns_none(self, tmp_path):
        path = tmp_path / "book.pdf"
        make_pdf(path, 10)
        reader = PdfReader(str(path))
        chapters = sb.get_chapters_from_outline(reader, level=1, num_pages=10)
        assert chapters is None

    def test_level_deeper_than_outline_returns_none(self, tmp_path):
        path = tmp_path / "book.pdf"
        make_pdf_with_outline(
            path,
            [("Ch1", 0, 0), ("Ch2", 10, 0)],
            num_pages=20,
        )
        reader = PdfReader(str(path))
        chapters = sb.get_chapters_from_outline(reader, level=5, num_pages=20)
        assert chapters is None

    def test_two_level_nested_outline(self, tmp_path):
        path = tmp_path / "book.pdf"
        make_pdf_with_outline(
            path,
            [
                ("Part1", 0, 0),
                ("Ch1", 0, 1),
                ("Ch2", 5, 1),
                ("Part2", 10, 0),
                ("Ch3", 10, 1),
                ("Ch4", 15, 1),
            ],
            num_pages=20,
        )
        reader = PdfReader(str(path))

        level1 = sb.get_chapters_from_outline(reader, level=1, num_pages=20)
        assert [c["title"] for c in level1] == ["Part1", "Part2"]
        assert level1[0]["start"] == 0 and level1[0]["end"] == 10
        assert level1[1]["start"] == 10 and level1[1]["end"] == 20

        level2 = sb.get_chapters_from_outline(reader, level=2, num_pages=20)
        assert [c["title"] for c in level2] == ["Ch1", "Ch2", "Ch3", "Ch4"]
        assert level2[0]["start"] == 0 and level2[0]["end"] == 5
        assert level2[-1]["end"] == 20

    def test_front_matter_gap_not_a_bug(self, tmp_path):
        path = tmp_path / "book.pdf"
        make_pdf_with_outline(
            path,
            [("Ch1", 5, 0), ("Ch2", 10, 0)],
            num_pages=20,
        )
        reader = PdfReader(str(path))
        chapters = sb.get_chapters_from_outline(reader, level=1, num_pages=20)
        # pages 0-4 are front matter, legitimately uncovered
        assert chapters[0]["start"] == 5


# ---------------------------------------------------------------------------
# write_chunks content correctness
# ---------------------------------------------------------------------------

class TestWriteChunks:
    def test_pages_map_correctly(self, tmp_path):
        src_path = tmp_path / "book.pdf"
        make_pdf(src_path, 30, width_base=100)
        reader = PdfReader(str(src_path))

        chunks = [
            {"title": "First", "start": 0, "end": 10},
            {"title": "Second", "start": 10, "end": 22},
            {"title": "Third", "start": 22, "end": 30},
        ]
        out_dir = tmp_path / "out"
        written = sb.write_chunks(reader, chunks, out_dir)

        assert len(written) == 3
        for chunk, file_path in zip(chunks, written):
            out_reader = PdfReader(str(file_path))
            assert len(out_reader.pages) == chunk["end"] - chunk["start"]
            for offset, page in enumerate(out_reader.pages):
                orig_page_idx = chunk["start"] + offset
                expected_width = 100 + orig_page_idx
                assert float(page.mediabox.width) == expected_width

    def test_filenames_zero_padded_to_chunk_count_width(self, tmp_path):
        src_path = tmp_path / "book.pdf"
        make_pdf(src_path, 5)
        reader = PdfReader(str(src_path))
        chunks = [{"title": f"c{i}", "start": i, "end": i + 1} for i in range(5)]
        out_dir = tmp_path / "out"
        written = sb.write_chunks(reader, chunks, out_dir)
        assert written[0].name.startswith("1_")
        assert written[-1].name.startswith("5_")

    def test_creates_out_dir(self, tmp_path):
        src_path = tmp_path / "book.pdf"
        make_pdf(src_path, 3)
        reader = PdfReader(str(src_path))
        out_dir = tmp_path / "nested" / "out"
        assert not out_dir.exists()
        sb.write_chunks(reader, [{"title": "a", "start": 0, "end": 3}], out_dir)
        assert out_dir.exists()

    def test_stale_chunks_from_prior_run_are_removed_but_unrelated_files_survive(self, tmp_path):
        src_path = tmp_path / "book.pdf"
        make_pdf(src_path, 20)
        reader = PdfReader(str(src_path))
        out_dir = tmp_path / "out"

        # First run: 12 chunks (2-digit padding).
        first_chunks = [{"title": f"c{i}", "start": i, "end": i + 1} for i in range(12)]
        sb.write_chunks(reader, first_chunks, out_dir)
        # Hand-placed, unrelated content (GH #4): must never be deleted.
        (out_dir / "my_notes.txt").write_text("keep me")
        (out_dir / "notes.pdf").write_bytes(b"not a chunk")
        sub = out_dir / "sub"
        sub.mkdir()
        (sub / "inner.txt").write_text("keep me too")
        assert len(list(out_dir.iterdir())) == 16  # 12 chunks + manifest + 3 user items

        # Second run: fewer chunks (1-digit padding) - old chunk files must not linger.
        second_chunks = [{"title": "only", "start": 0, "end": 5}]
        written = sb.write_chunks(reader, second_chunks, out_dir)

        remaining = {p.name for p in out_dir.iterdir()}
        assert remaining == {written[0].name, sb.MANIFEST_NAME, "my_notes.txt", "notes.pdf", "sub"}
        assert (out_dir / "my_notes.txt").read_text() == "keep me"
        assert (out_dir / "notes.pdf").read_bytes() == b"not a chunk"
        assert (sub / "inner.txt").read_text() == "keep me too"

    def test_repeated_split_same_plan_is_idempotent(self, tmp_path):
        src_path = tmp_path / "book.pdf"
        make_pdf(src_path, 6)
        reader = PdfReader(str(src_path))
        out_dir = tmp_path / "out"
        chunks = [{"title": "a", "start": 0, "end": 3}, {"title": "b", "start": 3, "end": 6}]
        sb.write_chunks(reader, chunks, out_dir)
        (out_dir / "my_notes.txt").write_text("keep me")
        written = sb.write_chunks(reader, chunks, out_dir)
        assert {p.name for p in out_dir.iterdir()} == {w.name for w in written} | {"my_notes.txt", sb.MANIFEST_NAME}

    def test_symlink_inside_out_dir_is_not_followed_or_deleted(self, tmp_path):
        src_path = tmp_path / "book.pdf"
        make_pdf(src_path, 3)
        reader = PdfReader(str(src_path))
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        target = tmp_path / "precious.pdf"
        target.write_bytes(b"precious")
        link = out_dir / "1_link.pdf"
        link.symlink_to(target)
        sb.write_chunks(reader, [{"title": "a", "start": 0, "end": 3}], out_dir)
        assert target.read_bytes() == b"precious"


class TestWriteChunksSafety:
    """GH #4 review round one: three P1s, synthetic fixtures only."""

    def _reader(self, tmp_path, pages=6):
        src = tmp_path / "book.pdf"
        make_pdf(src, pages)
        return PdfReader(str(src))

    def test_unrelated_pdf_matching_name_pattern_survives(self, tmp_path):
        reader = self._reader(tmp_path)
        out_dir = tmp_path / "out"
        sb.write_chunks(reader, [{"title": "a", "start": 0, "end": 3}, {"title": "b", "start": 3, "end": 6}], out_dir)
        (out_dir / "99_personal.pdf").write_bytes(b"mine")
        sb.write_chunks(reader, [{"title": "only", "start": 0, "end": 6}], out_dir)
        assert (out_dir / "99_personal.pdf").read_bytes() == b"mine"

    def test_legacy_untracked_file_colliding_with_output_name_is_refused(self, tmp_path):
        reader = self._reader(tmp_path)
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        (out_dir / "1_a.pdf").write_bytes(b"legacy")
        with pytest.raises(sb.OutputCollisionError, match="1_a.pdf"):
            sb.write_chunks(reader, [{"title": "a", "start": 0, "end": 3}], out_dir)
        assert (out_dir / "1_a.pdf").read_bytes() == b"legacy"
        assert not (out_dir / sb.MANIFEST_NAME).exists()
        assert [p.name for p in out_dir.iterdir()] == ["1_a.pdf"]

    def test_legacy_untracked_non_colliding_file_survives(self, tmp_path):
        reader = self._reader(tmp_path)
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        (out_dir / "7_old_tool_output.pdf").write_bytes(b"legacy")
        sb.write_chunks(reader, [{"title": "a", "start": 0, "end": 3}], out_dir)
        assert (out_dir / "7_old_tool_output.pdf").read_bytes() == b"legacy"

    def test_symlink_at_output_name_not_followed_target_unchanged(self, tmp_path):
        reader = self._reader(tmp_path)
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        target = tmp_path / "precious.txt"
        target.write_bytes(b"precious")
        (out_dir / "1_a.pdf").symlink_to(target)
        with pytest.raises(sb.OutputCollisionError):
            sb.write_chunks(reader, [{"title": "a", "start": 0, "end": 3}], out_dir)
        assert target.read_bytes() == b"precious"
        assert (out_dir / "1_a.pdf").is_symlink()

    def test_dangling_symlink_at_output_name_is_refused(self, tmp_path):
        reader = self._reader(tmp_path)
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        missing = tmp_path / "does_not_exist.txt"
        (out_dir / "1_a.pdf").symlink_to(missing)
        with pytest.raises(sb.OutputCollisionError):
            sb.write_chunks(reader, [{"title": "a", "start": 0, "end": 3}], out_dir)
        assert not missing.exists()

    def test_symlinked_output_dir_is_refused(self, tmp_path):
        reader = self._reader(tmp_path)
        real = tmp_path / "real"
        real.mkdir()
        link = tmp_path / "out"
        link.symlink_to(real, target_is_directory=True)
        with pytest.raises(sb.OutputCollisionError):
            sb.write_chunks(reader, [{"title": "a", "start": 0, "end": 3}], link)
        assert list(real.iterdir()) == []

    def test_owned_file_edited_by_user_is_treated_as_user_owned(self, tmp_path):
        reader = self._reader(tmp_path)
        out_dir = tmp_path / "out"
        sb.write_chunks(reader, [{"title": "a", "start": 0, "end": 3}], out_dir)
        (out_dir / "1_a.pdf").write_bytes(b"user edited")
        with pytest.raises(sb.OutputCollisionError):
            sb.write_chunks(reader, [{"title": "a", "start": 0, "end": 3}], out_dir)
        assert (out_dir / "1_a.pdf").read_bytes() == b"user edited"

    def test_stale_verified_owned_chunks_are_cleaned_up(self, tmp_path):
        reader = self._reader(tmp_path)
        out_dir = tmp_path / "out"
        sb.write_chunks(reader, [{"title": "a", "start": 0, "end": 3}, {"title": "b", "start": 3, "end": 6}], out_dir)
        written = sb.write_chunks(reader, [{"title": "x", "start": 0, "end": 6}], out_dir)
        names = {p.name for p in out_dir.iterdir()}
        assert names == {written[0].name, sb.MANIFEST_NAME}

    def test_corrupt_manifest_means_nothing_is_owned(self, tmp_path):
        reader = self._reader(tmp_path)
        out_dir = tmp_path / "out"
        written = sb.write_chunks(reader, [{"title": "a", "start": 0, "end": 3}], out_dir)
        (out_dir / sb.MANIFEST_NAME).write_text("{not json")
        with pytest.raises(sb.OutputCollisionError):
            sb.write_chunks(reader, [{"title": "a", "start": 0, "end": 3}], out_dir)
        assert written[0].exists()

    def test_manifest_cannot_claim_files_outside_output_dir(self, tmp_path):
        reader = self._reader(tmp_path)
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        victim = tmp_path / "victim.pdf"
        victim.write_bytes(b"victim")
        import json, hashlib
        digest = hashlib.sha256(b"victim").hexdigest()
        (out_dir / sb.MANIFEST_NAME).write_text(json.dumps({"version": 1, "files": {"../victim.pdf": digest}}))
        sb.write_chunks(reader, [{"title": "a", "start": 0, "end": 3}], out_dir)
        assert victim.read_bytes() == b"victim"

    def test_write_failure_preserves_previous_output_and_cleans_staging(self, tmp_path):
        reader = self._reader(tmp_path)
        out_dir = tmp_path / "out"
        first = [{"title": "a", "start": 0, "end": 3}, {"title": "b", "start": 3, "end": 6}]
        written = sb.write_chunks(reader, first, out_dir)
        before = {p.name: p.read_bytes() for p in out_dir.iterdir()}
        # Second plan fails midway: the second chunk points past the last page.
        bad = [{"title": "x", "start": 0, "end": 3}, {"title": "y", "start": 3, "end": 99}]
        with pytest.raises(Exception):
            sb.write_chunks(reader, bad, out_dir)
        after = {p.name: p.read_bytes() for p in out_dir.iterdir()}
        assert after == before
        assert all(w.exists() for w in written)

    def test_commit_failure_rolls_back(self, tmp_path, monkeypatch):
        reader = self._reader(tmp_path)
        out_dir = tmp_path / "out"
        sb.write_chunks(reader, [{"title": "a", "start": 0, "end": 3}, {"title": "b", "start": 3, "end": 6}], out_dir)
        before = {p.name: p.read_bytes() for p in out_dir.iterdir()}

        real_replace = sb.os.replace
        calls = {"n": 0}

        def flaky(src, dst):
            calls["n"] += 1
            if calls["n"] == 4:  # after two old files moved aside and one new placed
                raise OSError("simulated commit failure")
            return real_replace(src, dst)

        monkeypatch.setattr(sb.os, "replace", flaky)
        with pytest.raises(OSError):
            sb.write_chunks(reader, [{"title": "x", "start": 0, "end": 3}, {"title": "y", "start": 3, "end": 6}], out_dir)
        monkeypatch.undo()
        after = {p.name: p.read_bytes() for p in out_dir.iterdir()}
        assert after == before

    # ---- GH #4 review round two: two P1s -------------------------------

    @pytest.mark.parametrize("content", [b"my own notes", b"{not json", b'{"files": {}}', b'{"version": 1, "files": []}', b"[]"])
    def test_untracked_or_invalid_manifest_is_preserved_and_refused(self, tmp_path, content):
        reader = self._reader(tmp_path)
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        (out_dir / sb.MANIFEST_NAME).write_bytes(content)
        with pytest.raises(sb.OutputCollisionError, match="manifest"):
            sb.write_chunks(reader, [{"title": "a", "start": 0, "end": 3}], out_dir)
        assert (out_dir / sb.MANIFEST_NAME).read_bytes() == content
        assert [p.name for p in out_dir.iterdir()] == [sb.MANIFEST_NAME]

    def test_manifest_symlink_and_dangling_link_are_refused(self, tmp_path):
        reader = self._reader(tmp_path)
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        target = tmp_path / "precious.json"
        target.write_bytes(b"precious")
        (out_dir / sb.MANIFEST_NAME).symlink_to(target)
        with pytest.raises(sb.OutputCollisionError):
            sb.write_chunks(reader, [{"title": "a", "start": 0, "end": 3}], out_dir)
        assert target.read_bytes() == b"precious"
        (out_dir / sb.MANIFEST_NAME).unlink()
        (out_dir / sb.MANIFEST_NAME).symlink_to(tmp_path / "missing.json")
        with pytest.raises(sb.OutputCollisionError):
            sb.write_chunks(reader, [{"title": "a", "start": 0, "end": 3}], out_dir)
        assert not (tmp_path / "missing.json").exists()

    def test_valid_manifest_still_allows_resplit(self, tmp_path):
        reader = self._reader(tmp_path)
        out_dir = tmp_path / "out"
        sb.write_chunks(reader, [{"title": "a", "start": 0, "end": 3}], out_dir)
        written = sb.write_chunks(reader, [{"title": "a", "start": 0, "end": 3}], out_dir)
        assert written[0].exists()

    def test_rollback_failure_keeps_backup_and_reports_recovery(self, tmp_path, monkeypatch, capsys):
        reader = self._reader(tmp_path)
        out_dir = tmp_path / "out"
        first = [{"title": "a", "start": 0, "end": 3}, {"title": "b", "start": 3, "end": 6}]
        sb.write_chunks(reader, first, out_dir)
        old = {p.name: p.read_bytes() for p in out_dir.iterdir() if p.name != sb.MANIFEST_NAME}

        real_replace = sb.os.replace
        state = {"n": 0, "commit_failed": False}

        def flaky(src, dst):
            state["n"] += 1
            if state["n"] == 4:
                state["commit_failed"] = True
                raise OSError("simulated commit failure")
            # every restore (move from backup back into out_dir) fails too
            if state["commit_failed"] and "backup" in str(src):
                raise OSError("simulated restore failure")
            return real_replace(src, dst)

        monkeypatch.setattr(sb.os, "replace", flaky)
        with pytest.raises(sb.OutputRecoveryError) as ei:
            sb.write_chunks(reader, [{"title": "x", "start": 0, "end": 3}, {"title": "y", "start": 3, "end": 6}], out_dir)
        monkeypatch.undo()
        msg = str(ei.value)
        assert "INCOMPLETE" in msg and "simulated restore failure" in msg and "simulated commit failure" in msg
        staging = [p for p in out_dir.iterdir() if p.name.startswith(".staging-")]
        assert len(staging) == 1
        assert str(staging[0]) in msg
        backups = {p.name: p.read_bytes() for p in (staging[0] / "backup").iterdir()}
        assert backups == old  # last recoverable copy survived byte for byte

    def test_cli_reports_recovery_error_and_exits_nonzero(self, tmp_path, monkeypatch, capsys):
        src = tmp_path / "book.pdf"
        make_pdf(src, 4)
        def boom(*a, **k):
            raise sb.OutputRecoveryError("rollback INCOMPLETE; copies in /x")
        monkeypatch.setattr(sb, "write_chunks", boom)
        monkeypatch.setattr(sys, "argv", ["split_book.py", str(src), "--fixed", "4", "--out", str(tmp_path / "o")])
        with pytest.raises(SystemExit) as ei:
            sb.main()
        assert ei.value.code == 1
        assert "INCOMPLETE" in capsys.readouterr().err

    def test_cli_reports_collision_and_exits_nonzero(self, tmp_path):
        src = tmp_path / "book.pdf"
        make_pdf(src, 4)
        out_base = tmp_path / "chunks"
        book_out = out_base / "book"
        book_out.mkdir(parents=True)
        (book_out / "1_pages_1-4.pdf").write_bytes(b"mine")
        proc = subprocess.run(
            [sys.executable, str(Path(sb.__file__)), str(src), "--fixed", "4", "--out", str(out_base)],
            capture_output=True, text=True,
        )
        assert proc.returncode == 1
        assert "refusing to overwrite" in proc.stderr
        assert (book_out / "1_pages_1-4.pdf").read_bytes() == b"mine"


# ---------------------------------------------------------------------------
# Encryption
# ---------------------------------------------------------------------------

class TestEncryption:
    def test_empty_password_encrypted_opens_transparently(self, tmp_path):
        path = tmp_path / "enc.pdf"
        writer = PdfWriter()
        for i in range(5):
            writer.add_blank_page(width=100 + i, height=200)
        writer.encrypt(user_password="", owner_password="ownersecret")
        with open(path, "wb") as f:
            writer.write(f)

        reader, num_pages = sb.load_reader(str(path))
        assert num_pages == 5

    def test_real_password_encrypted_exits_with_qpdf_suggestion(self, tmp_path):
        path = tmp_path / "enc.pdf"
        writer = PdfWriter()
        for i in range(5):
            writer.add_blank_page(width=100 + i, height=200)
        writer.encrypt(user_password="secret123", owner_password="ownersecret")
        with open(path, "wb") as f:
            writer.write(f)

        result = subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parent.parent / "split_book.py"), str(path), "--list"],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 1
        assert "qpdf" in result.stderr


# ---------------------------------------------------------------------------
# CLI integration tests
# ---------------------------------------------------------------------------

SCRIPT = str(Path(__file__).resolve().parent.parent / "split_book.py")


def run_cli(args):
    return subprocess.run(
        [sys.executable, SCRIPT] + args,
        capture_output=True,
        text=True,
    )


class TestCLI:
    def test_missing_input_file(self, tmp_path):
        result = run_cli([str(tmp_path / "does_not_exist.pdf")])
        assert result.returncode == 1
        assert "not found" in result.stderr.lower()

    def test_no_outline_no_fallback_errors(self, tmp_path):
        path = tmp_path / "book.pdf"
        make_pdf(path, 10)
        result = run_cli([str(path)])
        assert result.returncode == 1
        assert "--level" in result.stderr or "--fixed" in result.stderr

    def test_fixed_overrides_existing_outline(self, tmp_path):
        path = tmp_path / "book.pdf"
        make_pdf_with_outline(path, [("Ch1", 0, 0), ("Ch2", 5, 0)], num_pages=10)
        result = run_cli([str(path), "--fixed", "3", "--list"])
        assert result.returncode == 0
        assert "pages_1-3" in result.stdout

    def test_fixed_zero_rejected(self, tmp_path):
        path = tmp_path / "book.pdf"
        make_pdf(path, 10)
        result = run_cli([str(path), "--fixed", "0", "--list"])
        assert result.returncode == 1
        assert "--fixed" in result.stderr
        assert "positive" in result.stderr.lower()

    def test_fixed_negative_rejected(self, tmp_path):
        path = tmp_path / "book.pdf"
        make_pdf(path, 10)
        result = run_cli([str(path), "--fixed", "-5", "--list"])
        assert result.returncode == 1
        assert "--fixed" in result.stderr

    def test_target_pages_negative_rejected_even_without_outline(self, tmp_path):
        path = tmp_path / "book.pdf"
        make_pdf(path, 10)
        result = run_cli([str(path), "--target-pages", "-5", "--list"])
        assert result.returncode == 1
        assert "--target-pages" in result.stderr
        assert "positive" in result.stderr.lower()

    def test_list_writes_zero_files(self, tmp_path):
        path = tmp_path / "book.pdf"
        make_pdf_with_outline(path, [("Ch1", 0, 0), ("Ch2", 5, 0)], num_pages=10)
        out_dir = tmp_path / "chunks"
        result = run_cli([str(path), "--out", str(out_dir), "--list"])
        assert result.returncode == 0
        assert not out_dir.exists()

    def test_full_write_produces_per_book_subfolder(self, tmp_path):
        path = tmp_path / "mybook.pdf"
        make_pdf_with_outline(path, [("Ch1", 0, 0), ("Ch2", 5, 0)], num_pages=10)
        out_dir = tmp_path / "chunks"
        result = run_cli([str(path), "--out", str(out_dir)])
        assert result.returncode == 0
        subfolder = out_dir / "mybook"
        assert subfolder.exists()
        pdfs = list(subfolder.glob("*.pdf"))
        assert len(pdfs) == 2

    def test_target_pages_total_page_count_matches(self, tmp_path):
        path = tmp_path / "mybook.pdf"
        make_pdf_with_outline(
            path,
            [("Ch1", 0, 0), ("Ch2", 10, 0), ("Ch3", 20, 0), ("Ch4", 45, 0)],
            num_pages=60,
        )
        out_dir = tmp_path / "chunks"
        result = run_cli([str(path), "--out", str(out_dir), "--target-pages", "25"])
        assert result.returncode == 0
        subfolder = out_dir / "mybook"
        total_pages = 0
        for pdf_file in subfolder.glob("*.pdf"):
            r = PdfReader(str(pdf_file))
            total_pages += len(r.pages)
        assert total_pages == 60

    def test_load_prints_filename_and_page_count(self, tmp_path):
        path = tmp_path / "mybook.pdf"
        make_pdf_with_outline(path, [("Ch1", 0, 0)], num_pages=7)
        result = run_cli([str(path), "--list"])
        assert "mybook.pdf" in result.stdout
        assert "7 pages" in result.stdout


# ---------------------------------------------------------------------------
# Real fixture (optional, skipped if no real book PDF is present)
# ---------------------------------------------------------------------------

REAL_BOOK = Path(__file__).resolve().parent.parent / "sample_book.pdf"


@pytest.mark.skipif(not REAL_BOOK.exists(), reason="no real book PDF present for manual testing")
class TestRealFixture:
    def test_real_book_loads_and_lists(self):
        result = run_cli([str(REAL_BOOK), "--list"])
        assert result.returncode == 0
        assert "Total chunks" in result.stdout
