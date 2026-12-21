"""Tests of how Pristine SDK's output is merged with the hand edits in an SDK repository."""

import subprocess

from pathlib import Path

from pristine_sdk.merge import _apply, _RECORD

import orjson
import pytest

BASE = "a\nb\nc\nd\ne\n"
"""A file as Pristine SDK last produced it."""


def write(root: Path, files: dict[str, str]) -> None:
    """Write files under a folder."""

    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")


def edit(root: Path, *, current: str) -> None:
    """Make `BASE` the last output of `x.py`, then edit the file by hand to `current`."""

    _apply({"x.py": BASE}, sdk=root)
    write(root, {"x.py": current})


def test_unedited_file_is_replaced(tmp_path: Path) -> None:
    edit(tmp_path, current=BASE)
    outcome = _apply({"x.py": "a\nb\nC\nd\ne\n"}, sdk=tmp_path)

    assert (tmp_path / "x.py").read_text() == "a\nb\nC\nd\ne\n"
    assert outcome.kept == []
    assert outcome.collisions == []


def test_edits_on_other_lines_are_combined(tmp_path: Path) -> None:
    edit(tmp_path, current="a\nb\nc\nd\ne\nhand\n")
    outcome = _apply({"x.py": "A\nb\nc\nd\ne\n"}, sdk=tmp_path)

    assert (tmp_path / "x.py").read_text() == "A\nb\nc\nd\ne\nhand\n"
    assert outcome.kept == ["x.py"]
    assert outcome.collisions == []


def test_collision_writes_both_versions_and_a_resolved_rerun_is_clean(tmp_path: Path) -> None:
    edit(tmp_path, current="a\nb\nhand\nd\ne\n")
    outcome = _apply({"x.py": "a\nb\nspec\nd\ne\n"}, sdk=tmp_path)
    text = (tmp_path / "x.py").read_text()

    assert outcome.collisions == ["x.py"]
    assert "<<<<<<< hand edits\nhand\n" in text
    assert "spec\n>>>>>>> new Pristine SDK output\n" in text

    with pytest.raises(RuntimeError, match="Resolve the conflicts"):
        _apply({"x.py": "a\nb\nspec\nd\ne\n"}, sdk=tmp_path)

    write(tmp_path, {"x.py": "a\nb\nhand and spec\nd\ne\n"})
    outcome = _apply({"x.py": "a\nb\nspec\nd\ne\n"}, sdk=tmp_path)

    assert (tmp_path / "x.py").read_text() == "a\nb\nhand and spec\nd\ne\n"
    assert outcome.kept == ["x.py"]
    assert outcome.collisions == []


def test_conflict_resolved_by_restoring_the_hand_version_is_reported_once(tmp_path: Path) -> None:
    edit(tmp_path, current="a\nb\nhand\nd\ne\n")
    _apply({"x.py": "a\nb\nspec\nd\ne\n"}, sdk=tmp_path)
    write(tmp_path, {"x.py": "a\nb\nhand\nd\ne\n"})
    outcome = _apply({"x.py": "a\nb\nspec\nd\ne\n"}, sdk=tmp_path)

    assert (tmp_path / "x.py").read_text() == "a\nb\nhand\nd\ne\n"
    assert outcome.kept == ["x.py"]
    assert outcome.collisions == []
    assert outcome.messages == [
        "x.py is again as it was before its conflict in the last run, so the change from the OpenAPI spec that collided with it is not in it."
    ]

    # The next run finds the hand version kept, as after any hand edit, and says nothing more.
    outcome = _apply({"x.py": "a\nb\nspec\nd\ne\n"}, sdk=tmp_path)

    assert outcome.kept == ["x.py"]
    assert outcome.messages == []


@pytest.mark.parametrize("resolved", ["a\nb\nspec\nd\ne\n", "a\nb\nhand and spec\nd\ne\n"])
def test_conflict_resolved_any_other_way_is_not_reported(tmp_path: Path, resolved: str) -> None:
    edit(tmp_path, current="a\nb\nhand\nd\ne\n")
    _apply({"x.py": "a\nb\nspec\nd\ne\n"}, sdk=tmp_path)
    write(tmp_path, {"x.py": resolved})
    outcome = _apply({"x.py": "a\nb\nspec\nd\ne\n"}, sdk=tmp_path)

    assert outcome.messages == []
    assert outcome.collisions == []


@pytest.mark.parametrize("keep", [frozenset(), frozenset({"x.py"})])
def test_conflict_stops_the_next_run_after_the_file_is_no_longer_produced(tmp_path: Path, keep: frozenset[str]) -> None:
    edit(tmp_path, current="a\nb\nhand\nd\ne\n")
    _apply({"x.py": "a\nb\nspec\nd\ne\n"}, sdk=tmp_path)

    with pytest.raises(RuntimeError, match=r"Resolve the conflicts from the last run first: x\.py\."):
        _apply({"y.py": "y\n"}, sdk=tmp_path, keep=keep)

    # A conflict whose first line was deleted by hand is still unresolved.
    unmarked = (tmp_path / "x.py").read_text().replace("<<<<<<< hand edits\n", "")
    write(tmp_path, {"x.py": unmarked})

    with pytest.raises(RuntimeError, match="Resolve the conflicts"):
        _apply({"x.py": "a\nb\nspec\nd\ne\n"}, sdk=tmp_path)


@pytest.mark.parametrize(
    "record",
    [
        b"",
        b"[]",
        b"{",
        b'{"x.py": ["a\\n"]}',
        b'{"files": {"x.py": "a"}, "conflicts": {}}',
        b'{"files": {"x.py": [1]}, "conflicts": {}}',
        b'{"files": {"../x.py": ["a\\n"]}, "conflicts": {}}',
        b'{"files": {"/x.py": []}, "conflicts": {}}',
        b'{"files": {}}',
        b'{"files": {}, "conflicts": {"x.py": 1}}',
        b'{"files": {}, "conflicts": {}, "marks": {"x.py": "a"}}',
    ],
)
def test_record_pristine_sdk_did_not_write_stops_the_run(tmp_path: Path, record: bytes) -> None:
    (tmp_path / _RECORD).write_bytes(record)

    with pytest.raises(RuntimeError, match="is not the record of a run of Pristine SDK"):
        _apply({"x.py": BASE}, sdk=tmp_path)


def test_hand_edit_equal_to_new_output_does_not_stop_the_run(tmp_path: Path) -> None:
    edit(tmp_path, current="a\nb\nc\nd\ne\nnew model\n")
    outcome = _apply({"x.py": "a\nb\nc\nd\ne\nnew model\n"}, sdk=tmp_path)

    assert (tmp_path / "x.py").read_text() == "a\nb\nc\nd\ne\nnew model\n"
    assert outcome.kept == []
    assert outcome.collisions == []


def test_file_no_longer_produced_is_deleted_unless_edited(tmp_path: Path) -> None:
    _apply({"x.py": BASE, "y.py": BASE}, sdk=tmp_path)
    write(tmp_path, {"y.py": BASE + "hand\n"})
    outcome = _apply({}, sdk=tmp_path)

    assert not (tmp_path / "x.py").exists()
    assert (tmp_path / "y.py").read_text() == BASE + "hand\n"
    assert outcome.kept == ["y.py"]
    assert outcome.collisions == []

    # A file no longer produced is deleted before a new file takes its place as a folder.
    _apply({"x.py": BASE}, sdk=tmp_path)
    _apply({"x.py/z.py": BASE}, sdk=tmp_path)

    assert (tmp_path / "x.py" / "z.py").read_text() == BASE

    # A folder whose files are deleted goes too, so that a new file can take its place.
    _apply({"x.py": BASE}, sdk=tmp_path)

    assert (tmp_path / "x.py").read_text() == BASE


def test_file_kept_by_hand_in_the_place_of_a_new_file_or_its_folder_is_reported_and_left(tmp_path: Path) -> None:
    _apply({"a": BASE, "b/c.py": BASE}, sdk=tmp_path)
    write(tmp_path, {"a": BASE + "hand\n", "b/c.py": BASE + "hand\n"})
    outcome = _apply({"a/z.py": BASE, "b": BASE}, sdk=tmp_path)

    # Neither new file is written, and each run reports it until the file or folder in its way is moved.
    assert (tmp_path / "a").read_text() == BASE + "hand\n"
    assert (tmp_path / "b" / "c.py").read_text() == BASE + "hand\n"
    assert sorted(outcome.collisions) == ["a/z.py", "b"]
    assert sorted(outcome.kept) == ["a", "b/c.py"]

    outcome = _apply({"a/z.py": BASE, "b": BASE}, sdk=tmp_path)

    assert sorted(outcome.collisions) == ["a/z.py", "b"]

    (tmp_path / "a").unlink()
    (tmp_path / "b" / "c.py").unlink()
    (tmp_path / "b").rmdir()
    outcome = _apply({"a/z.py": BASE, "b": BASE}, sdk=tmp_path)

    assert (tmp_path / "a" / "z.py").read_text() == BASE
    assert (tmp_path / "b").read_text() == BASE
    assert outcome.collisions == []


def test_file_that_is_not_text_stops_the_run(tmp_path: Path) -> None:
    _apply({"x.py": BASE}, sdk=tmp_path)
    (tmp_path / "x.py").write_bytes(b"\xff\n")

    with pytest.raises(RuntimeError, match="x.py is not UTF-8 text, so Pristine SDK cannot merge it"):
        _apply({"x.py": BASE}, sdk=tmp_path)


def test_kept_file_is_not_deleted(tmp_path: Path) -> None:
    _apply({"x.py": BASE, "y.py": BASE}, sdk=tmp_path)
    outcome = _apply({}, sdk=tmp_path, keep=frozenset({"y.py"}))

    assert not (tmp_path / "x.py").exists()
    assert (tmp_path / "y.py").read_text() == BASE
    assert outcome.kept == []
    assert outcome.collisions == []


def test_hand_deleted_file_stays_deleted_unless_the_spec_changes_it(tmp_path: Path) -> None:
    _apply({"x.py": BASE, "y.py": BASE}, sdk=tmp_path)
    (tmp_path / "x.py").unlink()
    (tmp_path / "y.py").unlink()
    outcome = _apply({"x.py": BASE, "y.py": BASE + "spec\n"}, sdk=tmp_path)

    assert not (tmp_path / "x.py").exists()
    assert (tmp_path / "y.py").read_text() == BASE + "spec\n"
    assert outcome.kept == ["x.py"]
    assert outcome.collisions == ["y.py"]


def test_file_without_a_last_output_merges_only_if_equal(tmp_path: Path) -> None:
    write(tmp_path, {"x.py": BASE, "y.py": "hand\n"})
    outcome = _apply({"x.py": BASE, "y.py": "spec\n"}, sdk=tmp_path)

    assert outcome.kept == []
    assert outcome.collisions == ["y.py"]


def test_base_ref_is_the_last_output_on_the_first_run(tmp_path: Path) -> None:
    sdk = tmp_path / "sdk"
    write(sdk, {"x.py": BASE, "old.sh": "old\n", "edited.sh": "old\n"})
    (sdk / "binary.png").write_bytes(b"\xff\x00")
    write(tmp_path, {"x.py": "the repository's own\n"})
    git = ["git", "-C", str(tmp_path), "-c", "user.name=test", "-c", "user.email=test@example.com"]

    for command in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "generated"], ["branch", "generated"]):
        subprocess.run([*git, *command], check=True)

    # The SDK is a folder of the repository, whose files are read from the ref relative to that folder.
    write(sdk, {"x.py": BASE + "hand\n", "edited.sh": "hand\n", "hand.py": "hand\n"})
    outcome = _apply({"x.py": "A\nb\nc\nd\ne\n"}, sdk=sdk, base_ref="generated")

    assert (sdk / "x.py").read_text() == "A\nb\nc\nd\ne\nhand\n"
    assert not (sdk / "old.sh").exists()
    assert (sdk / "edited.sh").read_text() == "hand\n"
    assert (sdk / "hand.py").read_text() == "hand\n"
    assert (sdk / "binary.png").read_bytes() == b"\xff\x00"

    assert outcome.kept == ["edited.sh", "x.py"]
    assert outcome.collisions == []
    assert outcome.messages == [
        "edited.sh was edited by hand, but Pristine SDK no longer produces it, so it is left in place."
    ]
    assert (sdk / _RECORD).exists()


def test_base_ref_without_a_file_treats_it_as_new(tmp_path: Path) -> None:
    write(tmp_path, {"x.py": BASE, "café.py": "é\n"})
    git = ["git", "-C", str(tmp_path), "-c", "user.name=test", "-c", "user.email=test@example.com"]

    for command in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "generated"], ["branch", "generated"]):
        subprocess.run([*git, *command], check=True)

    outcome = _apply({"x.py": BASE, "café.py": "é\nè\n", "y.py": "new\n"}, sdk=tmp_path, base_ref="generated")

    assert (tmp_path / "café.py").read_text(encoding="utf-8") == "é\nè\n"
    assert (tmp_path / "y.py").read_text() == "new\n"
    assert outcome.kept == []
    assert outcome.collisions == []

    # A ref git does not know stops the run.
    (tmp_path / _RECORD).unlink()

    with pytest.raises(RuntimeError, match="git cannot list the files of missing: "):
        _apply({"x.py": BASE}, sdk=tmp_path, base_ref="missing")


def test_base_ref_whose_files_git_cannot_read_stops_the_run(tmp_path: Path) -> None:
    origin = tmp_path / "origin"
    write(origin, {"x.py": BASE})
    git = ["git", "-C", str(origin), "-c", "user.name=test", "-c", "user.email=test@example.com"]

    for command in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "generated"]):
        subprocess.run([*git, *command], check=True)

    # A partial clone whose remote is gone cannot fetch the contents of a file.
    subprocess.run([*git, "config", "uploadpack.allowFilter", "true"], check=True)
    sdk = tmp_path / "sdk"
    subprocess.run(["git", "clone", "-q", "--filter=blob:none", "--no-checkout", origin.as_uri(), str(sdk)], check=True)
    origin.rename(tmp_path / "gone")

    with pytest.raises(RuntimeError, match="git cannot read the files of HEAD: "):
        _apply({"x.py": BASE}, sdk=sdk, base_ref="HEAD")

    # A repository that has lost the contents of a file answers that it is missing.
    (tmp_path / "gone").rename(origin)
    blob = subprocess.run([*git, "rev-parse", "HEAD:x.py"], capture_output=True, text=True, check=True).stdout.strip()
    (origin / ".git" / "objects" / blob[:2] / blob[2:]).unlink()

    with pytest.raises(RuntimeError, match=r"git has no copy of x\.py at HEAD; fetch HEAD in full"):
        _apply({"x.py": BASE}, sdk=origin, base_ref="HEAD")


def test_line_endings_are_kept(tmp_path: Path) -> None:
    _apply({"x.bat": "a\r\nb\r\n"}, sdk=tmp_path)
    outcome = _apply({"x.bat": "a\r\nb\r\n"}, sdk=tmp_path)

    assert (tmp_path / "x.bat").read_bytes() == b"a\r\nb\r\n"
    assert outcome.kept == []
    assert outcome.collisions == []


def test_file_checked_out_with_crlf_is_merged_as_its_lf_output(tmp_path: Path) -> None:
    _apply({"x.py": BASE, "y.py": BASE}, sdk=tmp_path)

    for name in ("x.py", "y.py"):
        (tmp_path / name).write_bytes(BASE.replace("\n", "\r\n").encode())

    (tmp_path / "y.py").write_bytes((BASE + "hand\n").replace("\n", "\r\n").encode())
    outcome = _apply({"x.py": "A\nb\nc\nd\ne\n", "y.py": "A\nb\nc\nd\ne\n"}, sdk=tmp_path)

    # The line endings alone are not a hand edit, and a hand edit is kept, with the file's own line endings.
    assert (tmp_path / "x.py").read_bytes() == b"A\r\nb\r\nc\r\nd\r\ne\r\n"
    assert (tmp_path / "y.py").read_bytes() == b"A\r\nb\r\nc\r\nd\r\ne\r\nhand\r\n"
    assert outcome.kept == ["y.py"]
    assert outcome.collisions == []


def test_conflict_markers_in_the_output_itself_do_not_stop_the_next_run(tmp_path: Path) -> None:
    # A description in the OpenAPI spec can have the text of a conflict marker, which Pristine SDK then writes.
    marked = "a\n<<<<<<< hand edits\nb\n"
    _apply({"x.py": marked}, sdk=tmp_path)
    outcome = _apply({"x.py": marked + "c\n"}, sdk=tmp_path)

    assert (tmp_path / "x.py").read_text() == marked + "c\n"
    assert outcome.kept == []
    assert outcome.collisions == []


def test_conflict_markers_a_hand_edit_adds_to_a_file_that_did_not_collide_do_not_stop_the_next_run(
    tmp_path: Path,
) -> None:
    # A guide can show the markers, as a hand edit to a file that has no conflict.
    edit(tmp_path, current="a\n`<<<<<<< hand edits` starts a conflict.\nb\nc\nd\ne\n")
    outcome = _apply({"x.py": BASE + "f\n"}, sdk=tmp_path)

    assert (tmp_path / "x.py").read_text() == "a\n`<<<<<<< hand edits` starts a conflict.\nb\nc\nd\ne\nf\n"
    assert outcome.kept == ["x.py"]
    assert outcome.collisions == []


def test_conflict_markers_of_the_output_stay_in_a_file_whose_conflict_was_resolved(tmp_path: Path) -> None:
    # The new output has the text of a marker, and collides with a hand edit; once the conflict is resolved, the marker of the output is no conflict.
    edit(tmp_path, current="hand\nb\nc\nd\ne\n")
    marked = "A\nb\nc\nd\n<<<<<<< hand edits\n"
    outcome = _apply({"x.py": marked}, sdk=tmp_path)
    write(tmp_path, {"x.py": marked})

    assert outcome.collisions == ["x.py"]
    assert _apply({"x.py": marked}, sdk=tmp_path).collisions == []


def test_conflict_markers_of_the_output_deleted_by_hand_do_not_hide_a_conflict_left_in_the_file(tmp_path: Path) -> None:
    # The output shows a conflict's markers, and a person deletes them but leaves the conflict the merge wrote.
    edit(tmp_path, current="hand\nb\nc\nd\ne\n")
    shown = "<<<<<<< hand edits\n>>>>>>> new Pristine SDK output\n"
    new = "A\nb\nc\nd\ne\n" + shown
    _apply({"x.py": new}, sdk=tmp_path)
    write(tmp_path, {"x.py": (tmp_path / "x.py").read_text().replace("e\n" + shown, "e\n")})

    with pytest.raises(RuntimeError, match=r"Resolve the conflicts from the last run first: x\.py\."):
        _apply({"x.py": new}, sdk=tmp_path)


def test_conflict_markers_a_hand_edit_adds_while_resolving_a_conflict_do_not_stop_the_next_run(tmp_path: Path) -> None:
    edit(tmp_path, current="hand\nb\nc\nd\ne\n")
    _apply({"x.py": "A\nb\nc\nd\ne\n"}, sdk=tmp_path)
    write(tmp_path, {"x.py": "hand\nb\nc\nd\ne\n<<<<<<< hand edits\nstarts a conflict.\n"})
    outcome = _apply({"x.py": "A\nb\nc\nd\ne\n"}, sdk=tmp_path)

    assert outcome.collisions == []
    assert (tmp_path / "x.py").read_text() == "hand\nb\nc\nd\ne\n<<<<<<< hand edits\nstarts a conflict.\n"


def test_produced_file_in_keep_is_still_merged(tmp_path: Path) -> None:
    edit(tmp_path, current="a\nb\nc\nd\ne\nhand\n")
    outcome = _apply({"x.py": "A\nb\nc\nd\ne\n"}, sdk=tmp_path, keep=frozenset({"x.py"}))

    assert (tmp_path / "x.py").read_text() == "A\nb\nc\nd\ne\nhand\n"
    assert outcome.kept == ["x.py"]


def test_unsafe_output_paths_are_rejected(tmp_path: Path) -> None:
    for bad in ("../escape.py", "/tmp/escape.py", "a/../../escape.py", "a\\b.py", "", ".", ".git/hooks/pre-commit"):
        with pytest.raises(RuntimeError, match="is not a relative path inside the SDK repository"):
            _apply({bad: "x\n"}, sdk=tmp_path)


def test_unsafe_marks_paths_in_record_are_rejected(tmp_path: Path) -> None:
    (tmp_path / _RECORD).write_bytes(
        orjson.dumps({"files": {}, "conflicts": {}, "marks": {"../escape.py": ["<<<<<<< hand edits\n"]}})
    )

    with pytest.raises(RuntimeError, match="is not the record of a run of Pristine SDK"):
        _apply({"x.py": "a\n"}, sdk=tmp_path)


def test_crlf_unresolved_conflict_is_still_detected(tmp_path: Path) -> None:
    _apply({"x.bat": "a\r\nb\r\nc\r\n"}, sdk=tmp_path)
    (tmp_path / "x.bat").write_bytes(b"hand\r\nb\r\nc\r\n")
    outcome = _apply({"x.bat": "new\r\nb\r\nc\r\n"}, sdk=tmp_path)

    assert outcome.collisions == ["x.bat"]

    with pytest.raises(RuntimeError, match=r"Resolve the conflicts from the last run first: x\.bat\."):
        _apply({"x.bat": "new\r\nb\r\nc\r\n"}, sdk=tmp_path)


def test_symlinks_are_blocked_and_never_overwritten(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("secret\n")
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    sdk = tmp_path / "sdk"
    sdk.mkdir()
    (sdk / "x.py").symlink_to(outside)
    (sdk / "sub").symlink_to(outside_dir)

    outcome = _apply({"x.py": "new\n", "sub/y.py": "new\n"}, sdk=sdk)

    assert outside.read_text() == "secret\n"
    assert not (outside_dir / "y.py").exists()
    assert outcome.collisions == ["sub/y.py", "x.py"]

    record = orjson.loads((sdk / _RECORD).read_bytes())
    assert set(record["conflicts"]) == {"x.py", "sub/y.py"}


def test_hand_deleted_file_changed_by_spec_records_conflict(tmp_path: Path) -> None:
    _apply({"x.py": BASE}, sdk=tmp_path)
    (tmp_path / "x.py").unlink()
    outcome = _apply({"x.py": "A\nb\nc\nd\ne\n"}, sdk=tmp_path)

    assert outcome.collisions == ["x.py"]
    record = orjson.loads((tmp_path / _RECORD).read_bytes())
    assert "x.py" in record["conflicts"]
