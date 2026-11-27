import stat
import subprocess
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from zipfile import ZipFile, ZipInfo


SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "verify_site_preview.py"
PREVIEW_FOOTER = (
    '<footer style="max-width:72rem;margin:1.5rem auto;padding:0 1rem 1rem;'
    'color:var(--muted,#605b57);font-size:.875rem">체험 장부는 이 브라우저에 저장됩니다. · '
    '<a href="/?example=month-close&amp;scope=shared#month-close">월말 점검 예시</a> · '
    '<a href="/features/">기능 목록</a> · '
    '<a href="/product-review/">제품 기획 리뷰</a> · '
    '<a href="/?example=previous" id="example-history">이전 체험 장부</a></footer>'
)


class SitePreviewParityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.source = Path(temp.name) / "source"
        self.source.mkdir()
        self.dist = Path(temp.name) / "dist"
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "test@example.test")

        modules = {
            "index.html": "/app.js",
            "assets/index.html": "/assets/assets.js",
            "tools/index.html": "/tools/tools.js",
        }
        for page, module in modules.items():
            html = f'<script type="module" src="{module}"></script>\n<body>\n'
            if page == "index.html":
                html += '<p id="loading" class="loading" role="status">가계부를 여는 중…</p>\n'
            html += '<main>Canonical content</main>\n</body>\n'
            self.write(self.source, f"web/{page}", html.encode())
            site_html = html.replace(module, "/preview-shell.js")
            if page == "index.html":
                site_html = site_html.replace("가계부를 여는 중…", "가계부를 여는 중입니다. 처음 열 때는 잠시 걸립니다.")
                site_html = site_html.replace("</body>", PREVIEW_FOOTER + "</body>")
            self.write(self.dist, page, site_html.encode())
        static = {
            "app.js": b"export {};\n",
            "styles.css": b"main {}\n",
            "tools/vendor/zip-native.js": b"/* vendor */\n",
        }
        for name, content in static.items():
            self.write(self.source, f"web/{name}", content)
            self.write(self.dist, name, content)
        self.runtime = {"ledger/server.py": b"VALUE = 1\n", "fixtures/two-member-household.json": b"{}\n"}
        for name, content in self.runtime.items():
            self.write(self.source, name, content)
        self.write(self.source, "fixtures/private.xlsx", b"excluded fixture")
        self.git("add", ".")
        self.git("commit", "-qm", "Initial source")
        self.write_zip(self.runtime.items())

    @staticmethod
    def write(root, name, content):
        file = root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.source, text=True).strip()

    def write_zip(self, entries):
        path = self.dist / "preview-runtime/ledger.zip"
        path.parent.mkdir(exist_ok=True)
        with ZipFile(path, "w") as archive, warnings.catch_warnings():
            warnings.filterwarnings("ignore", message="Duplicate name:")
            for name, content in entries:
                archive.writestr(name, content)

    def verify(self, *args):
        return subprocess.run(
            [sys.executable, SCRIPT, self.dist, *args], cwd=self.source, capture_output=True, text=True
        )

    def test_accepts_committed_files_with_known_preview_adapters(self):
        (self.source / "web/app.js").write_text("uncommitted changes")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(self.git("rev-parse", "HEAD"), result.stdout)

    def test_ref_checks_original_version_after_head_changes(self):
        (self.source / "web/app.js").write_text("new committed content")
        self.git("commit", "-qam", "Change web source")
        result = self.verify("--ref", "HEAD^")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(self.git("rev-parse", "HEAD^"), result.stdout)
        self.assertNotEqual(self.verify().returncode, 0)

    def test_detects_html_changes_beyond_known_adapters(self):
        for name, old, new in (
            ("assets/index.html", "Canonical content", "Different content"),
            ("tools/index.html", 'src="/preview-shell.js"', 'src="/another.js"'),
            ("index.html", 'id="example-history"', 'id="unknown-link"'),
        ):
            with self.subTest(name=name):
                target = self.dist / name
                original = target.read_text()
                target.write_text(original.replace(old, new))
                result = self.verify()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(name, result.stderr)
                target.write_text(original)

    def test_detects_changed_vendored_web_file(self):
        path = "tools/vendor/zip-native.js"
        (self.dist / path).write_text("modified vendor")
        result = self.verify()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(path, result.stderr)

    def test_rejects_symlink_to_matching_web_file(self):
        path = self.dist / "app.js"
        path.unlink()
        path.symlink_to(self.source / "web/app.js")
        result = self.verify()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("symlink", result.stderr)

    def test_rejects_runtime_drift_duplicate_and_unexpected_members(self):
        server = "ledger/server.py"
        fixture = "fixtures/two-member-household.json"
        fixture_only = [(fixture, self.runtime[fixture])]
        source = fixture_only + [(server, self.runtime[server])]
        symlink = ZipInfo(server)
        symlink.create_system = 3
        symlink.external_attr = stat.S_IFLNK << 16
        for entries, detail in (
            (fixture_only, f"{server}: missing ZIP member"),
            (source + [(server, self.runtime[server])], f"{server}: duplicate ZIP member"),
            (source + [("fixtures/private.xlsx", b"data")], "fixtures/private.xlsx: unexpected ZIP member"),
            (fixture_only + [(server, b"VALUE = 2\n")], f"{server}: ZIP bytes differ from Git"),
            (fixture_only + [(symlink, self.runtime[server])], f"{server}: expected a regular ZIP member"),
        ):
            with self.subTest(detail=detail):
                self.write_zip(entries)
                result = self.verify()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(detail, result.stderr.splitlines())
