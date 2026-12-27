"""Installed copy: where its data lives, and taking over the data of a checkout."""

import stat
import sys
from pathlib import Path

import pytest

from app import cli, importer, paths
from app.db.sqlite_store import PaperMeta, SqliteStore
from app.importer import ImportFailed, import_from


def add(store, path, kind, key=None):
    store.upsert_paper(PaperMeta(path=path, title=path, kind=kind, citation_key=key), [(1, "本文")])


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    data = root / "backend" / "data"
    (data / "sources").mkdir(parents=True)
    (data / "sources" / "abc.pdf").write_bytes(b"%PDF")
    blob = data / "models" / "blobs" / "x"
    blob.parent.mkdir(parents=True)
    blob.write_text("weights", encoding="utf-8")
    if sys.platform != "win32":
        (data / "models" / "link").symlink_to("blobs/x")
    (root / "papers").mkdir()
    (root / "backend" / ".env").write_text(
        "ANTHROPIC_API_KEY=old\nMAX_EVIDENCE=7\n", encoding="utf-8"
    )
    (root / ".env").write_text(
        "ANTHROPIC_API_KEY=sk-root\nDB_PATH=data/tadasu.sqlite3\nPAPERPILE_DIR=../papers\n",
        encoding="utf-8",
    )
    return root


def test_import_copies_everything_and_leaves_the_old_folder(repo, tmp_path):
    home = tmp_path / "home"
    store = SqliteStore(repo / "backend/data/tadasu.sqlite3")
    add(store, "/drive/Smith 2020 - X.pdf", "paperpile", "smith2020")
    add(store, str(repo / "backend/data/sources/abc.pdf"), "pdf")
    # Still open, so these rows are only in the -wal file: they must come along
    import_from(repo, home)
    store.close()

    copied = SqliteStore(home / "data/tadasu.sqlite3")
    found = {r.kind: r.path for r in copied.list_sources(("paperpile", "pdf"))}
    copied.close()
    assert found["paperpile"] == "/drive/Smith 2020 - X.pdf"
    # Not the original: deleting the source here would delete that file
    assert Path(found["pdf"]) == Path("data/sources/abc.pdf")
    assert (home / found["pdf"]).read_bytes() == b"%PDF"
    assert (home / "data/models/blobs/x").read_text(encoding="utf-8") == "weights"
    if sys.platform != "win32":
        assert (home / "data/models/link").is_symlink()
        assert (home / "data/models/link").read_text(encoding="utf-8") == "weights"

    env = (home / ".env").read_text(encoding="utf-8")
    assert "ANTHROPIC_API_KEY=sk-root" in env and "MAX_EVIDENCE=7" in env  # root file wins
    assert "DB_PATH" not in env and str((repo / "papers").resolve()) in env
    if sys.platform != "win32":
        assert stat.S_IMODE((home / ".env").stat().st_mode) == 0o600
        assert stat.S_IMODE(home.stat().st_mode) == 0o700
    assert (repo / ".env").is_file() and (repo / "backend/data/sources/abc.pdf").is_file()


def test_import_never_overwrites(repo, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".env").write_text("STRICT_LLM_MODEL=mine\n")
    with pytest.raises(ImportFailed, match="上書きはしません"):
        import_from(repo, home)
    assert (home / ".env").read_text() == "STRICT_LLM_MODEL=mine\n"
    assert not (home / "data").exists()


def test_import_refuses_wrong_folders(repo, tmp_path):
    with pytest.raises(ImportFailed, match="見つかりません"):
        import_from(tmp_path / "missing", tmp_path / "home")
    (tmp_path / "empty").mkdir()
    with pytest.raises(ImportFailed, match="見つかりません"):
        import_from(tmp_path / "empty", tmp_path / "home")
    with pytest.raises(ImportFailed, match="同じ"):
        import_from(repo, repo / "backend")


def test_interrupted_import_can_be_repeated(repo, tmp_path, monkeypatch):
    SqliteStore(repo / "backend/data/tadasu.sqlite3").close()
    home = tmp_path / "home"

    def fail(*_):
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(importer, "_copy_index", fail)
        with pytest.raises(OSError):
            import_from(repo, home)
    import_from(repo, home)
    assert (home / "data/tadasu.sqlite3").is_file()


def test_home_is_the_checkout_unless_installed(monkeypatch, tmp_path):
    monkeypatch.delenv("TADASU_HOME", raising=False)
    assert paths.IS_CHECKOUT and paths.home_dir() == paths.BACKEND_DIR
    monkeypatch.setattr(paths, "IS_CHECKOUT", False)
    monkeypatch.setattr(paths.sys, "platform", "darwin")
    assert paths.home_dir() == Path.home() / "Library/Application Support/Tadasu"
    monkeypatch.setattr(paths.sys, "platform", "linux")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert paths.home_dir() == tmp_path / "xdg" / "tadasu"
    monkeypatch.setattr(paths.sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    assert paths.home_dir() == tmp_path / "local" / "Tadasu"
    monkeypatch.setenv("TADASU_HOME", str(tmp_path / "x"))
    assert paths.home_dir() == tmp_path / "x"


def test_import_command_reports_failure(monkeypatch, tmp_path):
    monkeypatch.setenv("TADASU_HOME", str(tmp_path / "home"))
    with pytest.raises(SystemExit, match="取り込めませんでした"):
        cli.main(["--import-from", str(tmp_path / "missing")])
