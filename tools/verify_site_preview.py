"""Compare a Sites dist directory with committed family-ledger web and runtime source."""

import argparse
import stat
import subprocess
import sys
from collections import Counter
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError


FIXTURE = "fixtures/two-member-household.json"
RUNTIME_ARCHIVE = "preview-runtime/ledger.zip"
PAGE_MODULES = {
    "web/index.html": "/app.js",
    "web/assets/index.html": "/assets/assets.js",
    "web/tools/index.html": "/tools/tools.js",
}
LOADING = '<p id="loading" class="loading" role="status">{}</p>'
PREVIEW_FOOTER = (
    '<footer style="max-width:72rem;margin:1.5rem auto;padding:0 1rem 1rem;'
    'color:var(--muted,#605b57);font-size:.875rem">체험 장부는 이 브라우저에 저장됩니다. · '
    '<a href="/?example=month-close&amp;scope=shared#month-close">월말 점검 예시</a> · '
    '<a href="/features/">기능 목록</a> · '
    '<a href="/product-review/">제품 기획 리뷰</a> · '
    '<a href="/?example=previous" id="example-history">이전 체험 장부</a></footer>'
)


def git(*args):
    return subprocess.check_output(["git", *args])


def read_source(revision):
    web, runtime = {}, {}
    tree = git("ls-tree", "-rz", "--full-tree", revision, "--", "web", "ledger", FIXTURE)
    for record in tree.decode().split("\0")[:-1]:
        metadata, name = record.split("\t", 1)
        mode, _, _ = metadata.split()
        path = PurePosixPath(name)
        if path.parts[0] == "web":
            destination = web
        elif name == FIXTURE or (path.parent == PurePosixPath("ledger") and path.suffix == ".py"):
            destination = runtime
        else:
            continue
        if mode not in {"100644", "100755"}:
            raise ValueError(f"{name}: expected a regular Git file")
        destination[name] = git("show", f"{revision}:{name}")
    if not PAGE_MODULES.keys() <= web.keys() or FIXTURE not in runtime or len(runtime) < 2:
        raise ValueError("Expected all three web pages, ledger Python files, and the synthetic fixture in Git")
    return web, runtime


def preview_html(name, canonical):
    module_tag = '<script type="module" src="{}"></script>'
    replacements = [(module_tag.format(PAGE_MODULES[name]), module_tag.format("/preview-shell.js"))]
    if name == "web/index.html":
        replacements.extend([
            (LOADING.format("가계부를 여는 중…"), LOADING.format("가계부를 여는 중입니다. 처음 열 때는 잠시 걸립니다.")),
            ("</body>", PREVIEW_FOOTER + "</body>"),
        ])
    for old, new in replacements:
        old_bytes = old.encode()
        if canonical.count(old_bytes) != 1:
            raise ValueError(f"{name}: expected exactly one canonical HTML adapter location for {old!r}")
        canonical = canonical.replace(old_bytes, new.encode(), 1)
    return canonical


def regular_file(directory, name):
    path = directory
    for part in PurePosixPath(name).parts:
        path /= part
        if path.is_symlink():
            raise ValueError(f"{name}: symlink at {path}")
    if not path.is_file():
        raise ValueError(f"{name}: missing regular file in Sites dist")
    return path


def verify_runtime(path, expected):
    with ZipFile(path) as archive:
        entries = archive.infolist()
        counts = Counter(entry.orig_filename for entry in entries)
        errors = [f"{name}: duplicate ZIP member" for name, count in counts.items() if count > 1]
        errors.extend(f"{name}: unexpected ZIP member" for name in sorted(counts.keys() - expected.keys()))
        errors.extend(f"{name}: missing ZIP member" for name in sorted(expected.keys() - counts.keys()))
        if errors:
            return errors
        for entry in entries:
            name = entry.orig_filename
            mode = stat.S_IFMT(entry.external_attr >> 16)
            if mode not in {0, stat.S_IFREG}:
                errors.append(f"{name}: expected a regular ZIP member")
            elif entry.file_size != len(expected[name]) or archive.read(entry) != expected[name]:
                errors.append(f"{name}: ZIP bytes differ from Git")
        return errors


def verify(directory, revision):
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError(f"{directory}: expected a Sites dist directory without a symlink")
    web, runtime = read_source(revision)
    errors = []
    for name, expected in web.items():
        try:
            adapter_description = ""
            if name in PAGE_MODULES:
                expected = preview_html(name, expected)
                adapter_description = " after allowed preview adapters"
            actual = regular_file(directory, name.removeprefix("web/")).read_bytes()
            if actual != expected:
                errors.append(f"{name}: Sites bytes differ from Git{adapter_description}")
        except (OSError, ValueError) as error:
            errors.append(str(error))
    try:
        errors.extend(verify_runtime(regular_file(directory, RUNTIME_ARCHIVE), runtime))
    except (BadZipFile, OSError, RuntimeError, ValueError, ZlibError) as error:
        errors.append(f"{RUNTIME_ARCHIVE}: {error}")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", type=Path, help="Sites dist directory to verify")
    parser.add_argument("--ref", default="HEAD", help="Canonical Git revision of the current repository")
    args = parser.parse_args()
    try:
        revision = git("rev-parse", "--verify", "--end-of-options", f"{args.ref}^{{commit}}").decode().strip()
        errors = verify(args.dist, revision)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        errors = [str(error)]
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    print(f"Sites preview matches {revision}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
