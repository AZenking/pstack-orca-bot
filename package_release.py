"""Build a reproducible offline distribution from explicitly selected sources."""

from pathlib import Path
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED
import manage


def build(out):
    manage.verify()
    root = manage.ROOT
    paths = [
        "README.md",
        "NOTICE.md",
        "docs/sharing.md",
        "manage.py",
        "package_release.py",
        "bundle.json",
        "defaults.json",
        "upstream/pstack/LICENSE",
        "upstream/pstack/upstream.lock",
        "tests/test_install.py",
        "tests/test_community.py",
        "tests/test_lifecycle.py",
        "tests/test_harness_check.py",
        "tests/test_orchestration.py",
    ]
    for folder in ("runtime", "share", "upstream/pstack/skills", "upstream/pstack/overrides"):
        paths.extend(folder + "/" + k for k in manage.hashes(root / folder))
    out.mkdir(exist_ok=True)
    manage.check(not out.is_symlink(), "拒绝链接输出目录")
    archive = out / "pstack-orca-bot.zip"
    checksum = archive.with_suffix(".zip.sha256")
    manage.check(not archive.is_symlink() and not checksum.is_symlink(), "拒绝链接输出文件")
    with ZipFile(archive, "w") as zipfile:
        for path in sorted(paths):
            f = root / path
            manage.check(not f.is_symlink() and f.resolve() == f, "拒绝链接输入")
            info = ZipInfo("pstack-orca-bot/" + path)
            info.external_attr = (
                0o100755
                if path.removeprefix("upstream/pstack/skills/") in manage.EXECUTABLES
                else 0o100644
            ) << 16
            zipfile.writestr(info, f.read_bytes(), compress_type=ZIP_DEFLATED)
    checksum.write_text(manage.digest(archive) + "  " + archive.name + "\n")
    print(checksum.read_text().strip())


if __name__ == "__main__":
    build(Path(__file__).resolve().parent / "dist")
