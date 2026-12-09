"""Discover voucher files without changing the selected sources."""

import stat
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .models import CATEGORIES

VOUCHER_SUFFIXES = frozenset({".pdf", ".jpg", ".jpeg", ".png"})


@dataclass(frozen=True, slots=True)
class ImportFile:
    path: Path
    category: str


@dataclass(frozen=True, slots=True)
class ImportScan:
    files: tuple[ImportFile, ...]
    skipped_non_vouchers: int
    failures: tuple[tuple[Path, str], ...]
    has_directories: bool


def scan_import_paths(paths: Iterable[Path], default_category: str) -> ImportScan:
    """Scan mixed inputs, honoring classification folders inside each selected tree."""
    files: list[ImportFile] = []
    failures: list[tuple[Path, str]] = []
    skipped = 0
    has_directories = False
    pending = [(Path(path), default_category) for path in reversed(tuple(paths))]
    while pending:
        path, category = pending.pop()
        name = path.name
        if name.startswith((".", "~$")) or name.casefold() == "__macosx":
            continue
        try:
            info = path.lstat()
            if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_HIDDEN:
                continue
            # Links and junctions may escape the selected folder or point to a parent.
            reparse_tag = getattr(info, "st_reparse_tag", 0)
            if stat.S_ISLNK(info.st_mode) or reparse_tag in {stat.IO_REPARSE_TAG_MOUNT_POINT, stat.IO_REPARSE_TAG_SYMLINK}:
                continue
            if stat.S_ISDIR(info.st_mode):
                has_directories = True
                if name in CATEGORIES:
                    category = name
                children = sorted(path.iterdir(), key=lambda child: (child.name.casefold(), child.name), reverse=True)
                pending.extend((child, category) for child in children)
            elif stat.S_ISREG(info.st_mode) and path.suffix.lower() in VOUCHER_SUFFIXES:
                files.append(ImportFile(path, category))
            else:
                skipped += 1
        except OSError as error:
            failures.append((path, error.strerror or str(error)))

    return ImportScan(tuple(files), skipped, tuple(failures), has_directories)
