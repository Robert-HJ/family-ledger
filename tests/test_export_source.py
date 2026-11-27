import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile


SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "export_source.py"


class SourceExportTests(unittest.TestCase):
    def test_refresh_carries_only_committed_files_and_recoverable_branch_history(self):
        with tempfile.TemporaryDirectory() as temp:
            source, output = Path(temp) / "source", Path(temp) / "exports"
            source.mkdir()
            output.mkdir()

            def git(*args, cwd=source):
                return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()

            git("init", "-qb", "main")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "test@example.test")
            (source / "private.sqlite3").write_text("synthetic untracked data")
            revisions = []
            for content in ("first", "second"):
                (source / "ledger.txt").write_text(content)
                git("add", "ledger.txt")
                git("commit", "-qm", content)
                revisions.append(git("rev-parse", "HEAD"))
                result = subprocess.run([sys.executable, SCRIPT, output], cwd=source, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                with ZipFile(output / "family-ledger.zip") as archive:
                    self.assertEqual(archive.comment.decode(), revisions[-1])
                    self.assertEqual(archive.read("family-ledger/ledger.txt").decode(), content)
                    self.assertNotIn("family-ledger/private.sqlite3", archive.namelist())
            clone = Path(temp) / "recovered"
            git("clone", "-q", str(output / "family-ledger.bundle"), str(clone))
            self.assertEqual(git("rev-parse", "HEAD", cwd=clone), revisions[1])
            self.assertEqual(git("rev-parse", "HEAD^", cwd=clone), revisions[0])
            self.assertFalse((clone / "private.sqlite3").exists())
