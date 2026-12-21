"""Writing Pristine SDK's output into an SDK repository while keeping the hand edits made there."""

import hashlib
import tempfile
import subprocess

from typing import cast
from pathlib import Path, PurePosixPath

import orjson
import msgspec

_RECORD = ".pristine-sdk.json"
"""The file in the SDK repository that contains Pristine SDK's output from its last run, which is the base of each three-way merge, and, for each file that collided in that run, the hash of its hand version and the places of its conflicts."""

_LABELS = ("hand edits", "last Pristine SDK output", "new Pristine SDK output")
"""The labels of the three versions in a conflict."""

_CONFLICT = (f"<<<<<<< {_LABELS[0]}", f">>>>>>> {_LABELS[2]}")
"""The first and last lines of a conflict that a merge writes."""


class _Outcome(msgspec.Struct):
    """What a merge did."""

    kept: list[str]
    """The files in which a hand edit was kept."""

    collisions: list[str]
    """The files in which a hand edit and a change from the OpenAPI spec collided. Each contains both versions between conflict markers, or is described by a message."""

    messages: list[str]
    """An explanation of each collision that conflict markers cannot show, such as a hand-deleted file that the OpenAPI spec changed."""


def _is_safe_path(path: str) -> bool:
    """Return whether a path is a relative POSIX path inside the SDK repository."""

    parts = PurePosixPath(path).parts

    return (
        bool(path)
        and "\\" not in path
        and "\0" not in path
        and not PurePosixPath(path).is_absolute()
        and not Path(path).is_absolute()
        and bool(parts)
        and not any(part in (".", "..", ".git") for part in parts)
    )


def _read_record(sdk: Path, *, base_ref: str | None) -> tuple[dict[str, str], dict[str, str], dict[str, list[str]]]:
    """Return Pristine SDK's last output, from the record or, where there is no record, from the files of a git ref, and, for each file that collided in the last run, the hash of its hand version and the places of its conflicts.

    Args:
        sdk (Path): The root of the SDK repository.

        base_ref (str | None): A git ref of the SDK repository whose files are all the last output, such as the previous generator's `generated` branch, read only where the repository has no record. Its text files are read; a file that is not UTF-8 text, a symbolic link, and a submodule are not.

    Returns:
        The text of each file of the last output, the SHA-256 hash of the hand version of each file that collided in the last run, and the lines that mark the places of that file's conflicts, as `_marks` returns them. Each is keyed by its path relative to the root of the SDK repository.

    Raises:
        RuntimeError: The record is not one Pristine SDK wrote, or git cannot list or read the files of `base_ref`."""

    record = sdk / _RECORD

    # A record is a JSON object that has the lines of each file, by its path inside the repository, and the hash and the marks of each collided file, by its path. Any other record cannot be the base of a merge, and a path outside the repository would let the record delete a file there. A hash and the marks are only compared, so their paths are never opened. A record from before Pristine SDK recorded marks has none.
    if record.exists():
        try:
            parsed: object = orjson.loads(record.read_bytes())

        except orjson.JSONDecodeError:
            parsed = None

        files = cast("dict[str, object]", parsed).get("files") if isinstance(parsed, dict) else None
        conflicts = cast("dict[str, object]", parsed).get("conflicts") if isinstance(parsed, dict) else None
        marks = cast("dict[str, object]", parsed).get("marks", {}) if isinstance(parsed, dict) else None

        if not (
            isinstance(files, dict)
            and isinstance(conflicts, dict)
            and isinstance(marks, dict)
            and all(
                _is_safe_path(path) and isinstance(lines, list) and all(isinstance(line, str) for line in lines)
                for path, lines in cast("dict[str, object]", files).items()
            )
            and all(
                _is_safe_path(path) and isinstance(digest, str)
                for path, digest in cast("dict[str, object]", conflicts).items()
            )
            and all(
                _is_safe_path(path) and isinstance(lines, list) and all(isinstance(line, str) for line in lines)
                for path, lines in cast("dict[str, object]", marks).items()
            )
        ):
            raise RuntimeError(
                f"{record} is not the record of a run of Pristine SDK, a JSON object that has the lines of each file by its path in the repository and the hash and the marks of each file that collided. Restore it from git, or delete it to merge as if Pristine SDK had not run before."
            )

        return (
            {path: "".join(cast("list[str]", lines)) for path, lines in cast("dict[str, object]", files).items()},
            cast("dict[str, str]", conflicts),
            cast("dict[str, list[str]]", marks),
        )

    if base_ref is None:
        return {}, {}, {}

    resolved = subprocess.run(
        ["git", "-C", str(sdk), "rev-parse", "--verify", "--end-of-options", f"{base_ref}^{{tree}}"],
        capture_output=True,
    )

    if resolved.returncode:
        raise RuntimeError(
            f"git cannot list the files of {base_ref}: {resolved.stderr.decode('utf-8', 'replace').strip()}"
        )

    tree = resolved.stdout.decode("utf-8", "replace").strip()
    ls_tree = subprocess.run(["git", "-C", str(sdk), "ls-tree", "-r", "-z", tree], capture_output=True)

    if ls_tree.returncode:
        raise RuntimeError(
            f"git cannot list the files of {base_ref}: {ls_tree.stderr.decode('utf-8', 'replace').strip()}"
        )

    # Each entry is the file's mode, type, and object, then a tab and its path.
    entries = [entry.split("\t", 1) for entry in ls_tree.stdout.decode("utf-8", "surrogateescape").split("\0") if entry]
    blobs = [
        (details.split(" ")[2], name)
        for details, name in entries
        if details.split(" ")[:2] in (["100644", "blob"], ["100755", "blob"]) and "\n" not in name
    ]

    # A single `git cat-file` returns every file of the ref, each as a header line with its size, then its contents and a newline.
    cat_file = subprocess.run(
        ["git", "-C", str(sdk), "cat-file", "--batch"],
        input="".join(f"{oid}\n" for oid, _ in blobs).encode("utf-8", "surrogateescape"),
        capture_output=True,
    )

    # A partial clone fetches a file it lacks from its remote, and fails where it cannot.
    if cat_file.returncode:
        raise RuntimeError(
            f"git cannot read the files of {base_ref}: {cat_file.stderr.decode('utf-8', 'replace').strip()}"
        )

    batch = cat_file.stdout
    texts: dict[str, str] = {}
    offset = 0

    for _, name in blobs:
        header_end = batch.index(b"\n", offset)
        header = batch[offset:header_end]

        # A repository that lacks the contents of a file answers `missing` for it.
        if header.endswith(b" missing"):
            raise RuntimeError(
                f"git has no copy of {name} at {base_ref}; fetch {base_ref} in full and run Pristine SDK again."
            )

        size = int(header.rsplit(b" ", 1)[1])
        contents = batch[header_end + 1 : header_end + 1 + size]
        offset = header_end + 1 + size + 1

        try:
            texts[name] = contents.decode("utf-8")

        except UnicodeDecodeError:
            continue

    return texts, {}, {}


def _read(path: Path) -> str:
    """Return the text of a file, in UTF-8, with its line endings as they are.

    Raises:
        RuntimeError: The file is not UTF-8 text, so it cannot be merged."""

    try:
        return path.read_bytes().decode("utf-8")

    except UnicodeDecodeError as error:
        raise RuntimeError(f"{path} is not UTF-8 text, so Pristine SDK cannot merge it: {error}.") from error


def _merge_text(current: str, base: str, new: str) -> tuple[str, bool]:
    """Return the three-way merge of a file and whether it has a conflict.

    Args:
        current (str): The file as it is in the SDK repository.

        base (str): The file as Pristine SDK last produced it.

        new (str): The file as Pristine SDK now produces it.

    Returns:
        The merged text, with conflict markers around each collision, and whether there was a collision."""

    with tempfile.TemporaryDirectory() as scratch:
        paths = [Path(scratch) / name for name in ("current", "base", "new")]

        for path, text in zip(paths, (current, base, new), strict=True):
            path.write_bytes(text.encode("utf-8"))

        labels = [argument for label in _LABELS for argument in ("-L", label)]
        merge_file = subprocess.run(["git", "merge-file", "-p", *labels, *map(str, paths)], capture_output=True)

    # `git merge-file` exits with the number of conflicts, at most 127, and with a negative number, shown as 255, on an error.
    if not 0 <= merge_file.returncode <= 127:
        raise RuntimeError(f"git merge-file failed: {merge_file.stderr.decode('utf-8', 'replace').strip()}")

    return merge_file.stdout.decode("utf-8"), merge_file.returncode > 0


def _runs(text: str) -> set[str]:
    """Return each line of a text with its line ending, and each two lines in a row, joined, with their line endings in LF."""

    lines = text.replace("\r\n", "\n").splitlines(keepends=True)

    return {*lines, *(first + second for first, second in zip(lines, lines[1:], strict=False))}


def _marks(merged: str, versions: tuple[str, ...]) -> list[str]:
    """Return the lines that mark the places of the conflicts in a merged file: each first line of a conflict with the line after it, and each last line with the line before it.

    A mark that one of `versions`, the files merged, already has is left out, as it is text of the file, such as a guide that shows a conflict, rather than a place the merge wrote a conflict."""

    lines = merged.replace("\r\n", "\n").splitlines(keepends=True)
    present = {run for version in versions for run in _runs(version)}
    marks: list[str] = []

    for index, line in enumerate(lines):
        if line.rstrip("\n") == _CONFLICT[0]:
            marks.append("".join(lines[index : index + 2]))

        elif line.rstrip("\n") == _CONFLICT[1]:
            marks.append("".join(lines[max(index - 1, 0) : index + 1]))

    return [mark for mark in marks if mark not in present]


def _apply(
    output: dict[str, str], *, sdk: Path, base_ref: str | None = None, keep: frozenset[str] = frozenset()
) -> _Outcome:
    """Write Pristine SDK's output into an SDK repository, keeping hand edits by a three-way merge with the last output.

    A file nobody edited is replaced with the new output. In a file someone edited, the hand edits and the changes from the OpenAPI spec are both kept where they touch different lines. Where they touch the same lines, or lines next to each other, as two lines added at the same place do, both versions are written between conflict markers.

    A file Pristine SDK no longer produces is deleted unless it was edited or is in `keep`, and so is each folder its deletion empties. A file is not written where a file or folder kept by hand is in its place or its folder's place. The record is then replaced with the new output, less the files not written, so that a later run writes them.

    Args:
        output (dict[str, str]): The text of each file Pristine SDK now produces, by its path relative to the root of the SDK repository.

        sdk (Path): The root of the SDK repository.

        base_ref (str | None, optional): A git ref whose files are all the last output, used only where the repository has no record yet. Defaults to None.

        keep (frozenset[str], optional): The paths of files never deleted, the config's `keep_files`. Defaults to an empty set.

    Returns:
        The files in which hand edits were kept, the files in which they collided with changes from the OpenAPI spec, and the messages about them.

    Raises:
        RuntimeError: A file still contains a conflict from an earlier run, the record is not one Pristine SDK wrote, git cannot read `base_ref`, or git cannot merge a file."""

    for path in sorted(output):
        if not _is_safe_path(path):
            raise RuntimeError(f"{path!r} is not a relative path inside the SDK repository.")

    # A conflict is unresolved where a file still has a mark of a place the last run wrote one, which the record lists. Any other markers are text of the file, as a description in the OpenAPI spec or a guide that shows them can have.
    last, last_conflicts, last_marks = _read_record(sdk, base_ref=base_ref)
    unresolved: list[str] = []

    for path in sorted(last_marks):
        target = sdk / path
        folders = [sdk.joinpath(*Path(path).parts[:depth]) for depth in range(1, len(Path(path).parts))]
        symlinked = target.is_symlink() or any(folder.is_symlink() for folder in folders)

        if not symlinked and target.is_file() and not _runs(_read(target)).isdisjoint(last_marks[path]):
            unresolved.append(path)

    if unresolved:
        raise RuntimeError(f"Resolve the conflicts from the last run first: {', '.join(unresolved)}.")

    writes: dict[str, str] = {}
    deletions: list[str] = []
    kept: list[str] = []
    collisions: list[str] = []
    messages: list[str] = []
    conflicts: dict[str, str] = {}
    marks: dict[str, list[str]] = {}

    for path in sorted(output.keys() | last.keys()):
        new = output.get(path)
        base = last.get(path)
        target = sdk / path
        folders = [sdk.joinpath(*Path(path).parts[:depth]) for depth in range(1, len(Path(path).parts))]
        symlinked = target.is_symlink() or any(folder.is_symlink() for folder in folders)
        current = _read(target) if not symlinked and target.is_file() else None

        # A file whose lines end in CRLF, as Git on Windows can check out Pristine SDK's LF output, is merged with its lines ending in LF and written back with CRLF, so that the line endings are not a hand edit.
        use_crlf = current is not None and "\r\n" in current and "\r" not in (base or "") + (new or "")
        on_disk = current
        current = current.replace("\r\n", "\n") if use_crlf and current is not None else current

        if current is None:
            if new is None:
                continue

            if base is None or new != base:
                writes[path] = new

                # A folder or symbolic link in the file's place is reported where the file is written.
                if (
                    base is not None
                    and not symlinked
                    and not target.exists()
                    and not any(folder.is_file() for folder in folders)
                ):
                    collisions.append(path)
                    conflicts[path] = ""
                    messages.append(
                        f"{path} was deleted by hand, but the OpenAPI spec changed it, so the new output is written back."
                    )

            else:
                kept.append(path)

            continue

        if new is None:
            if path in keep:
                continue

            if current == base:
                deletions.append(path)

            # A file kept whole collides with nothing, so the run goes on.
            else:
                kept.append(path)
                messages.append(
                    f"{path} was edited by hand, but Pristine SDK no longer produces it, so it is left in place."
                )

            continue

        # A file that collided in the last run and is again exactly its hand version from before that run had its conflict resolved by dropping the change from the OpenAPI spec. That can be deliberate, so the run goes on.
        if path in last_conflicts and hashlib.sha256(current.encode("utf-8")).hexdigest() == last_conflicts[path]:
            messages.append(
                f"{path} is again as it was before its conflict in the last run, so the change from the OpenAPI spec that collided with it is not in it."
            )

        # A file as Pristine SDK last produced it, or already as it now produces it, takes the new output with no merge.
        merged, conflicted = (new, False) if current in (base, new) else _merge_text(current, base or "", new)

        if conflicted:
            collisions.append(path)
            conflicts[path] = hashlib.sha256(current.encode("utf-8")).hexdigest()
            marks[path] = _marks(merged, (current, base or "", new))

        elif merged != new:
            kept.append(path)

        merged = merged.replace("\n", "\r\n") if use_crlf else merged

        if merged != on_disk:
            writes[path] = merged

    # A file is deleted before any is written, as a new file's folder can take the place of a file that is no longer produced, and a new file can take the place of a folder whose files are deleted.
    for path in deletions:
        (sdk / path).unlink()

        for folder in (sdk / path).parents:
            if folder == sdk or any(folder.iterdir()):
                break

            folder.rmdir()

    blocked: set[str] = set()

    for path, text in writes.items():
        target = sdk / path
        folders = [sdk.joinpath(*Path(path).parts[:depth]) for depth in range(1, len(Path(path).parts))]

        # A file, folder, or symbolic link kept by hand in the place of the file, or of one of its folders, is left alone, and the file is left out of the record so that a later run writes it.
        if target.is_symlink() or target.is_dir() or any(folder.is_file() or folder.is_symlink() for folder in folders):
            blocked.add(path)
            collisions.append(path)
            conflicts[path] = ""
            messages.append(
                f"{path} cannot be written, as a file or folder kept by hand is in its place; move it, and run Pristine SDK again."
            )

            continue

        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode("utf-8"))

    (sdk / _RECORD).write_bytes(
        orjson.dumps(
            {
                "files": {path: text.splitlines(keepends=True) for path, text in output.items() if path not in blocked},
                "conflicts": conflicts,
                "marks": marks,
            },
            option=orjson.OPT_INDENT_2 | orjson.OPT_SORT_KEYS,
        )
        + b"\n"
    )

    return _Outcome(kept=kept, collisions=collisions, messages=messages)
