from pathlib import Path
import tempfile
import unittest

from konden.filesystem import (
    EnvironmentPermissionDenied,
    FileAccess,
    InvalidEnvironmentPath,
)


class EnvironmentPathContractTest(unittest.TestCase):
    def binding(
        self,
        root: Path,
        *,
        read_only_roots: tuple[Path, ...] = (),
    ) -> FileAccess:
        return FileAccess(cwd=root, read_only_roots=read_only_roots)

    def test_relative_path_resolves_from_binding_cwd(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cwd = root / "src"
            cwd.mkdir()

            resolved = self.binding(cwd).resolver.resolve("../docs/new.txt")

            expected = (root / "docs" / "new.txt").resolve()
            self.assertEqual(resolved.native_path, expected)
            self.assertEqual(resolved.display_path, str(expected))

    def test_display_path_round_trips_inside_and_outside_cwd(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            cwd = base / "project"
            outside = base / "other"
            cwd.mkdir()
            outside.mkdir()
            resolver = self.binding(cwd).resolver

            inside_target = cwd / "src" / "app.py"
            outside_target = outside / "event_adapters.json"

            self.assertEqual(resolver.resolve(".").display_path, ".")
            inside = resolver.resolve(str(inside_target))
            self.assertEqual(inside.display_path, "src/app.py")
            self.assertEqual(resolver.resolve(inside.display_path).native_path, inside_target.resolve())

            outside_resolved = resolver.resolve(str(outside_target))
            self.assertEqual(outside_resolved.display_path, str(outside_target.resolve()))
            self.assertEqual(
                resolver.resolve(outside_resolved.display_path).native_path,
                outside_target.resolve(),
            )

    def test_outside_symlink_is_accessible_and_displays_native_absolute_path(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "root"
            outside = base / "outside"
            root.mkdir()
            outside.mkdir()
            try:
                (root / "link").symlink_to(outside, target_is_directory=True)
            except OSError as exc:
                self.skipTest(f"当前环境无法创建符号链接: {exc}")

            resolved = self.binding(root).resolver.resolve("link/new.txt", access="write")

            self.assertEqual(resolved.native_path, (outside / "new.txt").resolve())
            self.assertEqual(resolved.display_path, str((outside / "new.txt").resolve()))

    def test_read_only_root_allows_reads_and_blocks_direct_or_symlink_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "root"
            materials = base / "materials"
            root.mkdir()
            materials.mkdir()
            sample = materials / "report.txt"
            sample.write_text("original", encoding="utf-8")
            resolver = self.binding(root, read_only_roots=(materials,)).resolver

            readable = resolver.resolve(str(sample), access="read")
            self.assertEqual(readable.native_path, sample.resolve())
            self.assertEqual(readable.display_path, str(sample.resolve()))

            with self.assertRaises(EnvironmentPermissionDenied):
                resolver.resolve(str(sample), access="write")
            with self.assertRaises(EnvironmentPermissionDenied):
                resolver.resolve(str(materials / "new.txt"), access="write")

            try:
                (root / "mat_link").symlink_to(materials, target_is_directory=True)
            except OSError:
                return
            with self.assertRaises(EnvironmentPermissionDenied):
                resolver.resolve("mat_link/report.txt", access="write")

    def test_rejects_empty_and_nul_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            resolver = self.binding(Path(directory)).resolver
            for bad in ("", "   ", "bad\x00path"):
                with self.subTest(bad=bad), self.assertRaises(InvalidEnvironmentPath):
                    resolver.resolve(bad)
