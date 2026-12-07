"""Keep new work under Desktop/VP and recover verified moved directories."""
from concurrent.futures import Future
from unittest.mock import Mock, patch

import test_pdf_downloads as preparation_fixtures
from test_regressions import OfflineTest, contest
from vp_helper import cli
from vp_helper.models import Reference, Submission, VPError
from vp_helper.resume_context import resume_state, restore_state_paths
from vp_helper.storage import read_history, read_json, read_vp_history, state_directory, update_history, workspace_directory, write_json


class WorkspaceTests(OfflineTest):
    def setUp(self):
        super().setUp()
        self.desktop = self.root / "Desktop"
        self.stack.enter_context(patch("vp_helper.storage.desktop", return_value=self.desktop))
        self.stack.enter_context(patch("vp_helper.resume_context.desktop", return_value=self.desktop))

    def moved_vp(self):
        c = contest()
        c.problems["B"] = "102"  # The synthetic external submitter requires contiguous IDs.
        folder = self.desktop / c.directory_name
        folder.mkdir(parents=True)
        path = state_directory() / "vp-qoj-2565-1000.json"
        state = {"contest": c.to_dict(), "url": c.url, "start_time": 1000, "handle": "example",
                 "directory": str(folder), "tmux_session": path.stem, "status": "running", "submissions": [],
                 "history_path": str(self.desktop / "vp_history.csv")}
        write_json(path, state)
        write_json(folder / "contest.json", {"handle": "example", "vp_context": {
            "state_path": str(path), "url": c.url, "handle": "example", "start_time": 1000}})
        moved = workspace_directory() / folder.name
        moved.parent.mkdir()
        folder.rename(moved)
        return path, state, moved

    def test_new_qoj_cf_and_gym_contests_use_the_vp_workspace(self):
        for platform in ("qoj", "cf", "gym"):
            with self.subTest(platform=platform):
                api, c = preparation_fixtures.PreparationTests.api(self, platform)
                c.directory_name = platform + " Example"
                with patch("vp_helper.cli.adapter", return_value=api), \
                     patch("vp_helper.cli.load_account", return_value={"download_pdfs": False}), \
                     patch("sys.stdin.isatty", return_value=True), \
                     patch("vp_helper.cli.shutil.which", return_value="tmux"), \
                     patch("vp_helper.cli.tmux_exists", return_value=False), patch("vp_helper.cli.console"):
                    _, state = cli.prepare_start(c.url)
                self.assertEqual(state["directory"], str(self.desktop / "VP" / c.directory_name))
                self.assertEqual(state["history_path"], str(self.desktop / "VP/vp_history.csv"))
                self.assertFalse((self.desktop / c.directory_name).exists())
                api.prepare.assert_called_once_with(download_pdfs=False)

    def test_existing_prepare_uses_verified_moved_folder_without_restarting_vp(self):
        path, state, moved = self.moved_vp()
        write_json(state_directory() / "current.json", {"state_path": str(path)})
        api, _ = preparation_fixtures.PreparationTests.api(self, "qoj")
        with patch("vp_helper.cli.adapter", return_value=api), \
             patch("vp_helper.cli.load_account", return_value={}), \
             patch("sys.stdin.isatty", return_value=True), \
             patch("vp_helper.cli.shutil.which", return_value="tmux"), \
             patch("vp_helper.cli.tmux_exists", return_value=True), patch("vp_helper.cli.console"):
            saved_path, restored = cli.prepare_start(state["url"])
        self.assertEqual(saved_path, path)
        self.assertEqual(restored["directory"], str(moved))
        self.assertEqual(restored["start_time"], state["start_time"])
        self.assertFalse((self.desktop / moved.name).exists())
        api.prepare.assert_not_called()
        api.start.assert_not_called()

    def test_url_finds_a_verified_folder_moved_to_vp_from_another_directory(self):
        path, state, moved = self.moved_vp()
        before = path.read_bytes()
        with patch("pathlib.Path.cwd", return_value=self.root):
            found, restored = resume_state(state["url"])
        self.assertEqual(found, path)
        self.assertEqual(restored["directory"], str(moved))
        self.assertEqual(restored["history_path"], str(workspace_directory() / "vp_history.csv"))
        self.assertEqual(restored["start_time"], state["start_time"])
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse((self.desktop / moved.name).exists())

    def test_moved_folder_with_a_different_binding_is_not_used(self):
        _, state, moved = self.moved_vp()
        cfg = read_json(moved / "contest.json")
        cfg["vp_context"]["start_time"] = 2000
        write_json(moved / "contest.json", cfg)
        with patch("pathlib.Path.cwd", return_value=self.root):
            with self.assertRaisesRegex(VPError, "directory is missing"):
                resume_state(state["url"])

    def test_existing_legacy_folder_and_custom_history_are_preserved(self):
        path, state, moved = self.moved_vp()
        original = self.desktop / moved.name
        original.mkdir()
        custom = str(self.root / "custom-history.csv")
        restored = restore_state_paths(path, {**state, "history_path": custom})
        self.assertEqual(restored["directory"], str(original))
        self.assertEqual(restored["history_path"], custom)

    def test_history_reads_legacy_without_writes_and_seeds_new_default(self):
        legacy = self.desktop / "vp_history.csv"
        target = workspace_directory() / "vp_history.csv"
        first = {"start_time": "first", "url": "https://qoj.ac/contest/1", "solved": "1"}
        second = {"start_time": "second", "url": "https://qoj.ac/contest/2", "solved": "2"}
        update_history(legacy, first)
        before = legacy.read_bytes()
        self.assertEqual(len(read_vp_history()), 1)
        self.assertFalse(target.parent.exists())
        update_history(target, second)
        self.assertEqual(len(read_history(target)), 2)
        update_history(target, {**first, "solved": "3"})
        merged = read_vp_history()
        self.assertEqual(len(merged), 2)
        self.assertEqual(next(r for r in merged if r["start_time"] == "first")["solved"], "3")
        self.assertEqual(legacy.read_bytes(), before)

    def test_monitor_restores_default_paths_before_writing_state_and_history(self):
        path, state, moved = self.moved_vp()
        api = Mock(handle="example", submissions_complete=True, submission_message="")
        api.submissions.return_value = [Submission("1", "me", "A", 60, "CORRECT")]
        api.reference.return_value = Reference(message="Original data unavailable")

        class Executor:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def submit(self, fn, *args):
                f = Future()
                f.set_result(fn(*args))
                return f

        view = Mock()
        view.input.side_effect = [True, True, False]
        with patch("vp_helper.cli.adapter", return_value=api), \
             patch("vp_helper.cli.ThreadPoolExecutor", return_value=Executor()), \
             patch("vp_helper.cli.TerminalDashboard") as panel, \
             patch("vp_helper.cli.time.time", return_value=20000), \
             patch("vp_helper.cli.time.monotonic", side_effect=[1, 2]), patch("vp_helper.cli.time.sleep"):
            panel.return_value.__enter__.return_value = view
            cli.monitor(path)
        saved = read_json(path)
        self.assertEqual(saved["directory"], str(moved))
        self.assertEqual(saved["history_path"], str(workspace_directory() / "vp_history.csv"))
        self.assertEqual(saved["start_time"], state["start_time"])
        self.assertTrue((workspace_directory() / "vp_history.csv").is_file())
        self.assertFalse((self.desktop / "vp_history.csv").exists())
        self.assertFalse((self.desktop / moved.name).exists())
