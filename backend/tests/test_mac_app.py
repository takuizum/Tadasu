import plistlib
import subprocess
import sys

import pytest

from app.mac_app import ICON, applescript_string, applet_source, build_app


def test_paths_are_quoted_for_applescript():
    assert applescript_string('/a "b"\\c') == '"/a \\"b\\"\\\\c"'
    source = applet_source("/Users/x y/.local/bin/tadasu", "/tmp/l")
    assert 'property tadasu : "/Users/x y/.local/bin/tadasu"' in source
    assert "--port 8000" in source


def test_icon_is_packaged():
    assert ICON.is_file() and ICON.read_bytes()[:4] == b"icns"


@pytest.mark.skipif(sys.platform != "darwin", reason="osacompile is macOS only")
def test_app_is_built_signed_and_replaced(tmp_path):
    app = build_app(tmp_path, tmp_path / "bin" / "tadasu", tmp_path / "logs")
    info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    assert info["CFBundleIdentifier"] == "io.github.takuizum.tadasu"
    assert "CFBundleIconName" not in info
    assert (app / "Contents" / "Resources" / "applet.icns").read_bytes() == ICON.read_bytes()
    assert not (app / "Contents" / "Resources" / "Assets.car").exists()
    subprocess.run(["codesign", "--verify", "--strict", str(app)], check=True)

    again = build_app(tmp_path, tmp_path / "bin" / "tadasu", tmp_path / "logs")
    assert again == app
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".app")] == ["Tadasu.app"]
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".tadasu-app-")]
