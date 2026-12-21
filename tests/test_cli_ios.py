"""Tests for the `ios` command: config contract, step argv and refusals."""

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from release_tool.cli import main
from release_tool.exceptions import ConfigurationError, IosReleaseError
from release_tool.ios_config import IosBuild, IosConfig, TestFlightMode
from release_tool.ios_release import IosRelease, IosRunOptions

INI = """[IOS]
beta_manifest = store/ios/beta.json
store_manifest = store/ios/manifest.json
expectations = store/ios/artifact_expectations.json
smoke_devices = iPhone 17 Pro, iPad Pro 11-inch (M5)
"""


@pytest.fixture
def app(tmp_path: Path) -> Path:
    """A minimal app tree under a path with spaces."""
    root = tmp_path / "my app" / "turbo habits"
    for rel in (
        "store/ios/beta.json",
        "store/ios/manifest.json",
        "store/ios/artifact_expectations.json",
        "tools/build_ios.sh",
        "tools/ios/smoke_simulator.sh",
        "tools/analyze_code.sh",
        "tools/check_translation_keys.sh",
        "tools/tests_unit_tests.sh",
    ):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("{}\n", encoding="utf-8")
    (root / "tools/release_create_ios.ini").write_text(INI, encoding="utf-8")
    return root


@pytest.fixture
def updater(tmp_path: Path) -> Path:
    root = tmp_path / "apple updater"
    root.mkdir()
    (root / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    exe = root / ".venv" / "bin" / "apple-updater"
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    exe.chmod(0o755)
    return root


def _config(app: Path, extra: str = "") -> IosConfig:
    ini = app / "tools/release_create_ios.ini"
    ini.write_text(INI + extra, encoding="utf-8")
    return IosConfig.from_ini_file(ini, app)


def _run(config: IosConfig, options: IosRunOptions) -> list[tuple[list[str], bool]]:
    calls: list[tuple[list[str], bool]] = []
    IosRelease(
        config,
        options,
        runner=lambda cmd, cwd, dry: calls.append((cmd, dry)),
        clock=lambda: 1234.9,
        environ={},
    ).run()
    return calls


def _options(updater: Path, **kw: object) -> IosRunOptions:
    base: dict[str, object] = {
        "updater_dir": updater,
        "profile": None,
        "dry_run": False,
        "skip_checks": True,
    }
    base.update(kw)
    return IosRunOptions(**base)  # type: ignore[arg-type]


class TestIosConfig:
    def test_defaults(self, app: Path) -> None:
        config = _config(app)
        assert config.build is IosBuild.ARCHIVE
        assert config.testflight is TestFlightMode.DRY_RUN
        assert config.smoke_devices == ("iPhone 17 Pro", "iPad Pro 11-inch (M5)")
        assert [c.name for c in config.checks] == [
            "analyze_code.sh",
            "check_translation_keys.sh",
            "tests_unit_tests.sh",
        ]
        assert config.archive_dir == app.resolve() / "build/ios/archives"

    @pytest.mark.parametrize(
        "extra",
        [
            "yes = 1\n",
            "publish = website\n",
            "channels = play\n",
            "internal = true\n",
            "git_push = 1\n",
        ],
    )
    def test_refuses_publishing_keys(self, app: Path, extra: str) -> None:
        with pytest.raises(ConfigurationError, match="Unknown"):
            _config(app, extra)

    def test_refuses_release_create_sections(self, app: Path) -> None:
        with pytest.raises(ConfigurationError, match="only \\[IOS\\]"):
            _config(app, "\n[Release]\nbuild_bat = tools/build_release.bat\n")

    @pytest.mark.parametrize("raw", ["../outside.json", "/etc/hosts"])
    def test_refuses_paths_outside_root(self, app: Path, raw: str) -> None:
        ini = app / "tools/release_create_ios.ini"
        ini.write_text(INI.replace("store/ios/beta.json", raw), encoding="utf-8")
        with pytest.raises(ConfigurationError, match="app root"):
            IosConfig.from_ini_file(ini, app)

    def test_missing_input_and_bad_enum(self, app: Path) -> None:
        (app / "store/ios/beta.json").unlink()
        with pytest.raises(ConfigurationError, match="not found"):
            _config(app)
        (app / "store/ios/beta.json").write_text("{}", encoding="utf-8")
        with pytest.raises(ConfigurationError, match="none \\| simulator \\| archive"):
            _config(app, "build = ipa\n")

    def test_simulator_needs_devices(self, app: Path) -> None:
        ini = app / "tools/release_create_ios.ini"
        ini.write_text(
            INI.replace("smoke_devices", "; smoke") + "build = simulator\n", encoding="utf-8"
        )
        with pytest.raises(ConfigurationError, match="smoke_devices"):
            IosConfig.from_ini_file(ini, app)


class TestIosRelease:
    def test_archive_flow_argv(self, app: Path, updater: Path) -> None:
        calls = _run(_config(app), _options(updater, skip_checks=False, profile="gorabbits"))
        cmds = [c for c, _ in calls]
        assert [Path(c[1]).name for c in cmds[:3]] == [
            "analyze_code.sh",
            "check_translation_keys.sh",
            "tests_unit_tests.sh",
        ]
        assert cmds[3][-2:] == ["--beta", str(app.resolve() / "store/ios/beta.json")]
        exe = str(updater / ".venv/bin/apple-updater")
        assert cmds[3][0] == exe  # the prepared entry point, never `uv run` or PATH
        assert cmds[5][:3] == ["sh", str(app.resolve() / "tools/build_ios.sh"), "archive"]
        archive = cmds[5][3]
        assert Path(archive).parent.parent == app.resolve() / "build/ios/archives"
        assert Path(archive).name == "Runner.xcarchive"
        assert cmds[6][1] == "inspect-artifact" and cmds[6][3] == archive
        assert cmds[6][-4:] == ["--since", "1234", "--profile", "gorabbits"]
        assert cmds[7][1:5] == ["testflight", "upload", "--profile", "gorabbits"]
        assert cmds[7][-1] == "--dry-run" and archive in cmds[7]
        assert all(not dry for _, dry in calls)
        # Paths with spaces stay single argv items; nothing goes through a shell.
        assert Path(cmds[3][0]).is_relative_to(updater)

    @pytest.mark.parametrize("mode", [TestFlightMode.DRY_RUN, TestFlightMode.UPLOAD])
    def test_appstore_delivery_uses_fresh_archive(
        self, app: Path, updater: Path, mode: TestFlightMode
    ) -> None:
        calls = _run(_config(app), _options(updater, profile="p", appstore=mode))
        cmds = [c for c, _ in calls]
        [metadata] = [cmd for cmd in cmds if cmd[1:3] == ["store", "submission"]]
        assert ("--apply" in metadata) == (mode is TestFlightMode.UPLOAD)
        assert metadata[3:7] == [
            "--profile",
            "p",
            "--manifest",
            str(app / "store/ios/manifest.json"),
        ]
        assert cmds[-1][1:5] == ["store", "upload", "--profile", "p"]
        assert cmds[-3][3] in cmds[-1]
        assert ("--dry-run" in cmds[-1]) == (mode is TestFlightMode.DRY_RUN)
        assert not any(c[1:3] == ["testflight", "upload"] for c in cmds)

    def test_dry_run_only_lints(self, app: Path, updater: Path) -> None:
        calls = _run(_config(app), _options(updater, dry_run=True, skip_checks=False, profile="p"))
        executed = [c for c, dry in calls if not dry]
        assert [c[-2] for c in executed] == ["--beta", "--manifest"]
        assert any(c[-1] == "--dry-run" and "upload" in c for c, dry in calls if dry)

    def test_simulator_flow_runs_smoke_and_skips_inspection(self, app: Path, updater: Path) -> None:
        opts = _options(updater, build=IosBuild.SIMULATOR, testflight=TestFlightMode.OFF)
        cmds = [c for c, _ in _run(_config(app), opts)]
        assert cmds[2][-1] == "simulator"
        assert cmds[3][2:] == ["iPhone 17 Pro", "iPad Pro 11-inch (M5)"]
        assert len(cmds) == 4

    def test_build_none_inspects_newest_complete_archive_without_freshness(
        self, app: Path, updater: Path
    ) -> None:
        opts = _options(updater, build=IosBuild.NONE)
        cmds = [c for c, _ in _run(_config(app), opts)]
        assert not any("inspect-artifact" in c for c in cmds)  # nothing archived yet
        runs = app / "build/ios/archives"
        for name, complete in (("20261201T000000Z-a", True), ("20261202T000000Z-b", False)):
            (runs / name / "Runner.xcarchive").mkdir(parents=True)
            if complete:
                (runs / name / "COMPLETE").touch()
        cmds = [c for c, _ in _run(_config(app), opts)]
        assert "inspect-artifact" in cmds[-1] and "--since" not in cmds[-1]
        assert str(runs.resolve() / "20261201T000000Z-a/Runner.xcarchive") in cmds[-1]

    def test_each_run_gets_its_own_archive_directory(self, app: Path, updater: Path) -> None:
        first = [c for c, _ in _run(_config(app), _options(updater))]
        second = [c for c, _ in _run(_config(app), _options(updater))]
        a = next(c[3] for c in first if "archive" in c[2:3])
        b = next(c[3] for c in second if "archive" in c[2:3])
        assert a != b

    def test_missing_prepared_updater_is_refused_without_fallback(
        self, app: Path, updater: Path
    ) -> None:
        (updater / ".venv/bin/apple-updater").unlink()
        with pytest.raises(IosReleaseError, match="missing"):
            _run(_config(app), _options(updater))
        assert not (updater / ".venv/bin/apple-updater").exists()

    def test_upload_requires_profile_and_no_dry_run(self, app: Path, updater: Path) -> None:
        with pytest.raises(IosReleaseError, match="profile"):
            IosRelease(_config(app), _options(updater, testflight=TestFlightMode.UPLOAD))
        with pytest.raises(IosReleaseError, match="dry-run"):
            IosRelease(
                _config(app),
                _options(updater, profile="p", dry_run=True, testflight=TestFlightMode.UPLOAD),
            )
        with pytest.raises(IosReleaseError, match="simulator"):
            IosRelease(_config(app), _options(updater, build=IosBuild.SIMULATOR))

    @pytest.mark.parametrize("var", ["CI", "TICKETS_WATCHER_COMMAND_RUN"])
    def test_upload_refused_when_unattended(self, app: Path, updater: Path, var: str) -> None:
        opts = _options(updater, profile="p", testflight=TestFlightMode.UPLOAD)
        with pytest.raises(IosReleaseError, match="unattended"):
            IosRelease(_config(app), opts, environ={var: "1"})
        IosRelease(_config(app), opts, environ={var: "0"})
        dry = _options(updater, profile="p", testflight=TestFlightMode.DRY_RUN)
        IosRelease(_config(app), dry, environ={var: "1"})

    @pytest.mark.parametrize("var", ["DART_DEFINES", "FLUTTER_TARGET", "EXTRA_FRONT_END_OPTIONS"])
    def test_inherited_build_inputs_refused(self, app: Path, updater: Path, var: str) -> None:
        with pytest.raises(IosReleaseError, match=var):
            IosRelease(_config(app), _options(updater, build=IosBuild.ARCHIVE), environ={var: ""})
        IosRelease(_config(app), _options(updater, build=IosBuild.NONE), environ={var: "x"})

    def test_upload_only_after_an_archive_in_the_same_run(self, app: Path, updater: Path) -> None:
        opts = _options(updater, profile="p", build=IosBuild.NONE, testflight=TestFlightMode.UPLOAD)
        with pytest.raises(IosReleaseError, match="build = archive"):
            IosRelease(_config(app), opts, environ={})

    @pytest.mark.parametrize(
        ("key", "script"),
        [
            ("checks", "tools/release_create.sh"),
            ("build_script", "tools/build_release.sh"),
            ("smoke_script", "tools/publish_website.sh"),
            ("checks", "tools/android_check.sh"),
            ("build_script", "tools/build_release.bat"),
        ],
    )
    def test_publishing_or_other_platform_scripts_refused(
        self, app: Path, key: str, script: str
    ) -> None:
        (app / script).parent.mkdir(parents=True, exist_ok=True)
        (app / script).write_text("exit 0\n")
        with pytest.raises(ConfigurationError):
            _config(app, f"{key} = {script}\n")

    def test_real_upload_has_no_dry_run_flag_and_no_auto_approval(
        self, app: Path, updater: Path
    ) -> None:
        opts = _options(updater, profile="p", testflight=TestFlightMode.UPLOAD)
        cmds = [c for c, _ in _run(_config(app), opts)]
        upload = cmds[-1]
        assert "upload" in upload and "--dry-run" not in upload and "--yes" not in upload

    def test_never_git_publish_or_other_platform(self, app: Path, updater: Path) -> None:
        for build in IosBuild:
            for tf in (TestFlightMode.OFF, TestFlightMode.DRY_RUN, TestFlightMode.UPLOAD):
                if build is IosBuild.SIMULATOR and tf is not TestFlightMode.OFF:
                    continue
                if build is not IosBuild.ARCHIVE and tf is TestFlightMode.UPLOAD:
                    continue
                opts = _options(updater, profile="p", skip_checks=False, build=build, testflight=tf)
                for cmd, _ in _run(_config(app), opts):
                    joined = " ".join(cmd)
                    assert cmd[0] in {"sh", str(updater / ".venv/bin/apple-updater")}
                    for banned in (
                        "git",
                        ".bat",
                        "build_release",
                        "flutter clean",
                        "android",
                        "--yes",
                    ):
                        assert banned not in joined.replace(str(app), "").replace(str(updater), "")

    def test_step_failure_stops_the_flow(self, app: Path, updater: Path) -> None:
        seen: list[list[str]] = []

        def failing(cmd: list[str], cwd: Path, dry: bool) -> None:
            seen.append(cmd)
            if "archive" in cmd:
                from release_tool.exceptions import ReleaseCreateError

                raise ReleaseCreateError("exit 65")

        with pytest.raises(IosReleaseError, match="exit 65"):
            IosRelease(_config(app), _options(updater, profile="p"), runner=failing).run()
        assert seen[-1][2] == "archive"


class TestIosCli:
    def _argv(self, app: Path, updater: Path, *extra: str) -> list[str]:
        return [
            "ios",
            str(app / "tools/release_create_ios.ini"),
            "--project-root",
            str(app),
            "--updater-dir",
            str(updater),
            *extra,
        ]

    @pytest.mark.parametrize("flag", ["--yes", "-y", "--internal"])
    def test_inherited_approvals_are_refused(self, app: Path, updater: Path, flag: str) -> None:
        with patch("release_tool.ios_release.run_command") as run:
            assert main(self._argv(app, updater, flag)) == 1
        run.assert_not_called()

    def test_dry_run_exit_zero(self, app: Path, updater: Path) -> None:
        with patch("release_tool.ios_release.run_command") as run:
            assert main(self._argv(app, updater, "--dry-run", "--profile", "p")) == 0
        dry_flags = [call.kwargs["dry_run"] for call in run.call_args_list]
        assert dry_flags[3:5] == [False, False]  # the two lint calls
        assert all(dry_flags[:3]) and all(dry_flags[5:])

    def test_missing_updater_and_bad_config_codes(self, app: Path, tmp_path: Path) -> None:
        assert main(self._argv(app, tmp_path / "nowhere")) == 1
        (app / "tools/release_create_ios.ini").write_text("[IOS]\nyes = 1\n", encoding="utf-8")
        updater = tmp_path / "u"
        updater.mkdir()
        (updater / "pyproject.toml").touch()
        assert main(self._argv(app, updater)) == 2

    def test_failed_step_returns_one(self, app: Path, updater: Path) -> None:
        with patch(
            "release_tool.ios_release.run_command",
            side_effect=__import__(
                "release_tool.exceptions", fromlist=["ReleaseCreateError"]
            ).ReleaseCreateError("boom"),
        ):
            assert main(self._argv(app, updater, "--skip-checks")) == 1

    def test_missing_tool_surfaces_as_failure(self, app: Path, updater: Path) -> None:
        def missing(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            raise FileNotFoundError(cmd[0])

        with patch("release_tool.bat_runner.subprocess.run", side_effect=missing):
            assert main(self._argv(app, updater, "--skip-checks")) == 1


class TestReviewFixes:
    def test_archive_dir_is_not_configurable(self, app: Path) -> None:
        with pytest.raises(Exception, match="archive_dir"):
            _config(app, "archive_dir = elsewhere\n")

    def test_build_none_never_reaches_testflight(self, app: Path, updater: Path) -> None:
        runs = app / "build/ios/archives/20261201T000000Z-a"
        (runs / "Runner.xcarchive").mkdir(parents=True)
        (runs / "COMPLETE").touch()
        opts = _options(updater, profile="p", build=IosBuild.NONE)
        cmds = [c for c, _ in _run(_config(app), opts)]
        assert "inspect-artifact" in cmds[-1]
        assert not any("testflight" in c for c in cmds)

    def test_updater_entry_point_must_stay_inside_the_checkout(
        self, app: Path, updater: Path, tmp_path: Path
    ) -> None:
        outside = tmp_path / "elsewhere"
        outside.mkdir()
        exe = outside / "apple-updater"
        exe.write_text("#!/bin/sh\n", encoding="utf-8")
        exe.chmod(0o755)
        link = updater / ".venv/bin/apple-updater"
        link.unlink()
        link.symlink_to(exe)
        with pytest.raises(IosReleaseError, match="outside"):
            _run(_config(app), _options(updater))


def test_privacy_order_and_isolation(app: Path, updater: Path) -> None:
    (app / "store/ios/privacy.json").write_text("[]")
    for mode in (TestFlightMode.UPLOAD, TestFlightMode.DRY_RUN):
        calls = _run(_config(app), _options(updater, profile="p", appstore=mode))
        cmds = [cmd for cmd, _ in calls]
        steps = [cmd for cmd in cmds if cmd[1:3] == ["store", "privacy"]]
        assert steps[0][-1] == "--lint" and "--archive" not in steps[0]
        inspect = next(cmd for cmd in cmds if cmd[1] == "inspect-artifact")
        assert cmds[cmds.index(inspect) + 1] == steps[1]
        assert inspect[3] in steps[1] and steps[1][-1] == "--lint"
        assert ("--offer" in cmds[-1]) == (mode is TestFlightMode.UPLOAD)
    calls = _run(_config(app), _options(updater, profile="p", testflight=TestFlightMode.UPLOAD))
    assert all(cmd[1:3] != ["store", "privacy"] for cmd, _ in calls)
