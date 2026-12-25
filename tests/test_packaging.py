"""Release metadata that is repeated outside the package."""

import re
from pathlib import Path

from pi_adjust import __version__

ROOT = Path(__file__).resolve().parents[1]


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def test_one_version_everywhere():
    assert re.fullmatch(r"\d+\.\d+\.\d+", __version__)
    assert f"/　 v{__version__}</p>" in read("docs/help.html")
    assert f'#define AppVersion "{__version__}"' in read("packaging/installer.iss")
    assert read("packaging/notices/THIRD_PARTY_NOTICES.txt").startswith(f"SPD PI Adjust {__version__} /")
    # The release workflow publishes the first section as the release notes.
    assert re.search(r"(?m)^## (\S+)", read("CHANGELOG.md"))[1] == __version__


def test_bundled_data_exists_and_is_listed_for_the_installer():
    script = read("packaging/build.ps1")
    bundled = re.findall(r"--add-data '([^':]+):", script)
    assert len(bundled) == 10
    for name in bundled:
        if not name.endswith(".ptx"):  # compiled by packaging/compile_cuda.py
            assert (ROOT / name).is_file(), name
    for image in re.findall(r'src="([^"]+\.png)"', read("docs/help.html")):
        assert f"docs/{image}" in bundled
