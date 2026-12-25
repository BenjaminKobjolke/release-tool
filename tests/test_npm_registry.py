"""Tests for how npm is called: environment, flags and answers."""

import json
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import MagicMock

import pytest

from release_tool.exceptions import NpmReleaseError
from release_tool.npm_config import NpmAccess, NpmConfig, NpmMode
from release_tool.npm_package import PackageId
from release_tool.npm_registry import (
    NPMJS,
    NpmCli,
    NpmRegistry,
    Published,
    Uploaded,
    npm_environment,
)

PACKAGE = PackageId("@demo/core", "1.2.3")
E404 = {
    "error": {
        "code": "E404",
        "summary": "Not Found - GET https://registry.npmjs.org/@demo%2fcore - Not found",
    }
}
NO_MATCH = {"error": {"code": "E404", "summary": "No match found for version 2.0.0"}}
STAGE_ID = "11111111-2222-4333-8444-555555555555"
DIRECT = NpmConfig(Path("."), NpmAccess.PUBLIC, NpmMode.DIRECT, "latest")
STAGE = NpmConfig(Path("."), NpmAccess.PUBLIC, NpmMode.STAGE, "latest")


def _registry(
    code: int, stdout: object, stderr: str = "", url: str = NPMJS
) -> tuple[NpmRegistry, MagicMock]:
    text = stdout if isinstance(stdout, str) else json.dumps(stdout)
    cli = MagicMock(spec=NpmCli)
    cli.capture.return_value = CompletedProcess([], code, text, stderr)
    cli.stream.return_value = 0
    return NpmRegistry(cli, url, PACKAGE, Path("work")), cli


def test_environment_drops_inherited_npm_settings() -> None:
    env = npm_environment(
        {
            "PATH": "bin",
            "npm_config_registry": "https://x.test/",
            "NPM_CONFIG_DRY_RUN": "true",
            "npm_config_@demo:registry": "https://x.test/",
            "Npm_Config_UserConfig": "C:/me/.npmrc",
            "NPM_TOKEN": "kept-for-npmrc",
        }
    )
    assert env == {
        "PATH": "bin",
        "Npm_Config_UserConfig": "C:/me/.npmrc",
        "NPM_TOKEN": "kept-for-npmrc",
    }


@pytest.mark.parametrize(
    ("mode", "command"), [(NpmMode.DIRECT, ["publish"]), (NpmMode.STAGE, ["stage", "publish"])]
)
@pytest.mark.parametrize(("dry_run", "flag"), [(True, "--dry-run"), (False, "--no-dry-run")])
def test_upload_pins_everything_npmrc_could_change(
    mode: NpmMode, command: list[str], dry_run: bool, flag: str
) -> None:
    registry, cli = _registry(0, "")

    registry.upload(NpmConfig(Path("."), NpmAccess.PUBLIC, mode, "next"), dry_run=dry_run)

    args = cli.stream.call_args.args[0]
    assert args[: len(command) + 1] == [*command, "./package.tgz"]
    assert [a for a in args if a.endswith("dry-run")] == [flag]
    for pin in (
        "--access=public",
        "--tag=next",
        "--ignore-scripts",
        "--no-force",
        "--fetch-retries=0",
        f"--registry={NPMJS}",
        f"--@demo:registry={NPMJS}",
        "--scope=",
    ):
        assert pin in args
    assert cli.stream.call_args.args[1] == Path("work")


def test_rehearsal_bypasses_a_proxy() -> None:
    registry, cli = _registry(0, "me", url="http://127.0.0.1:4873/")
    registry.account()
    assert registry.is_local
    assert "--noproxy=127.0.0.1" in cli.capture.call_args.args[0]


def test_lookups_never_answer_from_the_cache() -> None:
    registry, cli = _registry(0, {"@demo/core": "public"})
    registry.visibility()
    flags = cli.capture.call_args.args[0]
    assert {"--no-offline", "--no-prefer-offline", "--prefer-online"} <= set(flags)


def test_npm_is_asked_for_its_version_where_it_uploads() -> None:
    registry, cli = _registry(0, "")
    registry.npm_version()
    cli.version.assert_called_once_with(Path("work"))


def test_commands_for_the_operator_reach_the_same_registry() -> None:
    registry, _ = _registry(0, "", url="http://127.0.0.1:4873/")
    assert registry.operator_command("stage approve id-1") == (
        "npm stage approve id-1 --registry=http://127.0.0.1:4873/ --scope= "
        "--@demo:registry=http://127.0.0.1:4873/"
    )


@pytest.mark.parametrize("wrap", [False, True], ids=["npm11", "npm12"])
def test_published_versions(wrap: bool) -> None:
    body: object = {"versions": ["1.0.0", "1.1.0"], "dist-tags": {"latest": "1.1.0"}}
    registry, cli = _registry(0, [body] if wrap else body)
    assert registry.published() == Published(frozenset({"1.0.0", "1.1.0"}), "1.1.0")
    # With another default tag in .npmrc npm calls an existing package "not found".
    assert "--tag=latest" in cli.capture.call_args.args[0]


def test_single_version_is_a_string_in_npm_11() -> None:
    registry, _ = _registry(0, {"versions": "1.0.0", "dist-tags": {"latest": "1.0.0"}})
    assert registry.published() == Published(frozenset({"1.0.0"}), "1.0.0")


def test_absent_package_is_not_an_error_but_a_failed_lookup_is() -> None:
    registry, _ = _registry(1, E404)
    assert registry.published() is None

    timeout = {"error": {"code": "ETIMEDOUT", "summary": "request timed out"}}
    registry, _ = _registry(1, timeout)
    with pytest.raises(NpmReleaseError, match="request timed out"):
        registry.published()

    for garbage in ("garbage", {"error": "text"}):
        registry, _ = _registry(1, garbage, "npm error boom")
        with pytest.raises(NpmReleaseError, match="boom"):
            registry.published()


@pytest.mark.parametrize(
    "answer",
    [
        "",
        "not json",
        [],
        "null",
        [None],
        {"versions": None, "dist-tags": {"latest": "1.0.0"}},
        {"versions": [{}], "dist-tags": {"latest": "1.0.0"}},
        {"versions": ["1.0.0"], "dist-tags": "latest"},
        {"versions": ["1.0.0"], "dist-tags": {"next": "1.0.0"}},
    ],
)
def test_an_unclear_answer_never_means_a_new_package(answer: object) -> None:
    registry, _ = _registry(0, answer)
    with pytest.raises(NpmReleaseError):
        registry.published()


def test_a_missing_version_is_not_a_missing_package() -> None:
    # What npm says when `latest` names a version the registry does not list.
    registry, _ = _registry(1, NO_MATCH)
    with pytest.raises(NpmReleaseError, match="No match found"):
        registry.published()
    assert registry.uploaded(DIRECT) is None


def test_account_says_how_to_log_in() -> None:
    registry, _ = _registry(0, "shilo\n")
    assert registry.account() == "shilo"
    for code, stdout in ((1, ""), (0, "\n")):
        registry, _ = _registry(code, stdout, "npm error code E401\nnpm error 401 Unauthorized")
        with pytest.raises(NpmReleaseError, match="npm login"):
            registry.account()


def test_visibility_uses_the_config_word() -> None:
    registry, _ = _registry(0, {"@demo/core": "private"})
    assert registry.visibility() is NpmAccess.RESTRICTED
    registry, _ = _registry(0, {"@demo/core": "public"})
    assert registry.visibility() is NpmAccess.PUBLIC
    for unclear in ({}, [], {"@demo/core": 1}):
        registry, _ = _registry(0, unclear)
        with pytest.raises(NpmReleaseError, match="visibility"):
            registry.visibility()


def test_digest_of_the_published_version() -> None:
    registry, _ = _registry(0, ["sha512-abc"])
    assert registry.uploaded(DIRECT) == Uploaded("sha512-abc")
    registry, _ = _registry(1, E404)
    assert registry.uploaded(DIRECT) is None
    for unclear in ("", {"integrity": 1}):
        registry, _ = _registry(0, unclear)
        with pytest.raises(NpmReleaseError):
            registry.uploaded(DIRECT)


def _staged(**changes: object) -> dict[str, object]:
    item = {"id": STAGE_ID, "packageName": "@demo/core", "version": "1.2.3", "tag": "latest"}
    return {**item, "shasum": "2", **changes}


def test_staged_version_is_found_by_name_and_version() -> None:
    others = [_staged(version="1.2.2"), _staged(packageName="@demo/core-extra")]
    registry, _ = _registry(0, [*others, _staged(tag="next")])
    assert registry.uploaded(STAGE) == registry.staged() == Uploaded("2", "next", STAGE_ID)
    registry, _ = _registry(0, others)
    assert registry.staged() is None


def test_a_registry_without_stages_is_an_error() -> None:
    registry, _ = _registry(1, E404)
    with pytest.raises(NpmReleaseError, match="stage list"):
        registry.staged()


@pytest.mark.parametrize(
    "answer",
    [
        {},
        [None],
        [_staged(id=None)],
        # It ends up in a command the operator copies.
        [_staged(id="  ")],
        [_staged(id="x; other-command")],
        [_staged(shasum=None)],
    ],
)
def test_an_unclear_stage_list_is_an_error(answer: object) -> None:
    registry, _ = _registry(0, answer)
    with pytest.raises(NpmReleaseError):
        registry.staged()
