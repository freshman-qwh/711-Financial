import stat
from pathlib import Path
from types import SimpleNamespace

from reimbursement.importing import ImportFile, scan_import_paths


def create_file(root, name, content=b"test fixture"):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def test_scans_selected_files_and_recursive_folders_with_nearest_category(tmp_path):
    folder = tmp_path / "整包"
    standalone = create_file(tmp_path, "差旅/直接拖入.PDF")
    travel = create_file(folder, "差旅/八月/票据.JpEg")
    daily = create_file(folder, "差旅/日常/补充/a.jpg")
    miscellaneous = create_file(folder, "其他/b.png")
    default = create_file(folder, "差旅资料/c.pdf")
    contents = (standalone, travel, daily, miscellaneous, default)

    result = scan_import_paths([standalone, folder], "日常")

    assert result.files[0] == ImportFile(standalone, "日常")
    assert set(result.files[1:]) == {
        ImportFile(travel, "差旅"), ImportFile(daily, "日常"), ImportFile(miscellaneous, "其他"),
        ImportFile(default, "日常"),
    }
    assert result.has_directories and not result.failures and result.skipped_non_vouchers == 0
    assert all(path.read_bytes() == b"test fixture" for path in contents)


def test_ignores_hidden_and_temporary_entries_separately_from_unsupported_files(tmp_path):
    folder = tmp_path / "差旅"
    invoice = create_file(folder, "子文件夹/票据.pdf")
    for filename in (".隐藏/额外票据.pdf", ".隐藏凭证.png", "__MACOSX/资源分叉.pdf", "~$暂存.pdf", "~$临时.xlsx"):
        create_file(folder, filename)
    create_file(folder, "说明表.xlsx")
    create_file(folder, "子文件夹/清单.docx")

    result = scan_import_paths([folder], "其他")

    assert result.files == (ImportFile(invoice, "差旅"),)
    assert result.has_directories and result.skipped_non_vouchers == 2 and not result.failures


def test_ignores_windows_hidden_entries_and_directory_redirects(tmp_path, monkeypatch):
    hidden_file = create_file(tmp_path, "隐藏票据.pdf")
    hidden_folder = create_file(tmp_path, "隐藏目录/旅行票据.pdf").parent
    junction = create_file(tmp_path, "目录链接/不应跟随.pdf").parent
    visible = create_file(tmp_path, "可用凭证.pdf")
    original_lstat = Path.lstat

    def lstat(path):
        info = original_lstat(path)
        if path in (hidden_file, hidden_folder):
            return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=stat.FILE_ATTRIBUTE_HIDDEN)
        if path == junction:
            return SimpleNamespace(st_mode=info.st_mode, st_reparse_tag=stat.IO_REPARSE_TAG_MOUNT_POINT)
        return info

    monkeypatch.setattr(Path, "lstat", lstat)

    result = scan_import_paths([tmp_path], "日常")

    assert result.files == (ImportFile(visible, "日常"),)
    assert not result.failures and result.skipped_non_vouchers == 0


def test_missing_input_is_reported_without_discarding_valid_files(tmp_path):
    first = create_file(tmp_path, "发票.pdf")
    duplicate_content = create_file(tmp_path, "重命名副本.jpg")
    unsupported = create_file(tmp_path, "说明.docx")
    missing = tmp_path / "移动后找不到.pdf"

    result = scan_import_paths([first, duplicate_content, unsupported, missing], "日常")

    assert result.files == (ImportFile(first, "日常"), ImportFile(duplicate_content, "日常"))
    assert result.skipped_non_vouchers == 1 and not result.has_directories
    assert len(result.failures) == 1 and result.failures[0][0] == missing
