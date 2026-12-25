# Release Tool

CLI tool for releasing software via FTP, plus a `create` subcommand that runs a
project's whole release in one command.

## Installation

```bash
uv sync
```

## Usage

```bash
# Basic usage
release-tool myapp.exe config.ini

# With previous version for backup naming
release-tool myapp.zip config.ini --previous-version 1.9.5

# Preview without changes
release-tool dist/app.exe release.ini --dry-run

# Verbose output (debug logging)
release-tool myapp.exe config.ini --verbose
```

## Options

| Option | Description |
|--------|-------------|
| `--previous-version`, `-p` | Previous version string for backup folder naming (e.g., '1.0.0'). Used with `subfolder_naming = version`. If the version folder already exists, prompts to abort or overwrite. |
| `--dry-run` | Preview changes without uploading or modifying files |
| `--verbose` | Enable debug logging to trace FTP operations, file checks, and directory creation |

## Configuration

Create an INI configuration file:

```ini
[FTP]
host = ftp.example.com
port = 21
username = deploy_user
password = your_password
remote_path = /releases/myapp

[OldFileHandling]
; Policy: "delete" or "rename"
policy = rename
; Subfolder for backups (when policy = rename)
subfolder_base = old_versions
; Naming: "timestamp" (YYYYMMDD_HHMMSS) or "version" (uses --previous-version arg)
subfolder_naming = timestamp

[PreSigning]
; Enable pre-signing workflow (default: false)
enabled = true
; Method: "network" (default) or "remote"
method = network
; Network path where signing service monitors for files
network_path = \\SERVER\Signing
; Network path where signed files are placed by the signing service
network_path_signed = \\SERVER\Signing\signed
; Expected signer name to verify (CN field from certificate)
expected_signer = Your Company Name
; Poll interval in seconds (default: 10)
poll_interval = 10
; Timeout in seconds (default: 300 = 5 minutes)
timeout = 300
; For method = remote, use signer_dir instead of the network-only settings above
; signer_dir = D:/Tools/SafeNet Signer

[ReleaseNotes]
; Local path to release notes folder containing version subfolders (e.g., 1.0.0/, 1.0.1/)
path = D:/Projects/MyApp/release_notes
; Remote FTP path where release notes should be uploaded
remote_path = /public/sites/myapp/release_notes
```

### FTP profiles

Shared credentials and paths can live once in the gitignored
`ftp_profiles.ini` at this checkout's root. Projects select a named section with
`[FTP] profile = <name>` and may override any key locally. See
[`docs/FTP_PROFILES.md`](docs/FTP_PROFILES.md).

Check the login and configured remote folder for every saved profile with
`release-tool check-ftp` (or `tools\check_ftp.bat` from this checkout). The check
is read-only and supports `--profiles` and `--timeout`; see [the FTP profiles
guide](docs/FTP_PROFILES.md#check-all-profiles).

### Pre-Signing Workflow

When `[PreSigning]` is enabled, the tool performs the selected signing workflow before FTP upload.

#### Network method

1. Copies the executable to `network_path`
2. Waits for the signed file to appear in `network_path_signed`
3. Verifies the digital signature matches `expected_signer`
4. Moves the signed file back to the original location
5. Cleans up files from both network paths
6. Proceeds with FTP upload

This integrates with code signing services that monitor a network folder for files to sign and output signed files to a separate directory.

#### Remote method

Set `method = remote` and `signer_dir` to a local checkout of the SafeNet signer. Its
`config.json` must select client mode and contain the FTP host, credentials, polling interval,
and timeout. Those connection settings stay in the signer's configuration; `network_path`,
`network_path_signed`, `poll_interval`, and `timeout` are only used by the network method.

```ini
[PreSigning]
enabled = true
method = remote
signer_dir = D:\Tools\SafeNet Signer
expected_signer = Your Company Name
```

The release tool runs `sign.bat` from that checkout with `SIGNER_NO_PAUSE=1`. It streams the
signer's upload, waiting, and download progress to the console. When the signer exits
successfully, the tool verifies that the returned file's certificate matches `expected_signer`.
The release stops with a clear error for a non-zero exit:

- `1`: check the signer's `config.json`; `mode` must be `client`.
- `2`: the signing server reported that signing failed.
- `3`: the signer timed out waiting for the signed file; check its configured timeout.
- `4`: check the connection or file transfer to the signing server.

To test a signing setup without a release, run `tools\test_signing.bat "<profile name>"`. It
signs a copy of `examples\dummy.exe` with a named signing profile; see
[Test signing](docs/TEST_SIGNING.md).

### Release Notes Upload

When `[ReleaseNotes]` is configured, the tool automatically uploads new release notes folders after the main file upload:

1. Scans the local `path` for version folders (e.g., `1.0.0/`, `1.0.1/`)
2. Compares against existing folders on the remote `remote_path`
3. Uploads only new version folders and their contents
4. Existing folders are skipped

This allows you to maintain release notes locally and have them automatically synced during releases.

## Create a release (`create` subcommand)

The `create` subcommand orchestrates a full release for a project by sequencing
that project's existing batch files, git, and (only when release notes are
missing) a headless Codex call. Run it from the project root:

```bash
# End-user release: label, notes, build, translate, publish prompt, commit, tag
release-tool create

# Point at a specific config (default: release_create.ini in the cwd)
release-tool create release_create.ini

# Internal test build: skip release notes, tag as INTERNAL
release-tool create --internal

# Keep a manually set version name for one full release
release-tool create --keep-version-name

# Preview the resolved label and every command without executing anything
release-tool create --dry-run

# Unattended: answer every publish/commit/GitHub prompt with yes
release-tool create --yes

# Unattended: catch up automatically if the next label is already tagged
release-tool create --yes --bump-if-tagged
```

The Codex notes step runs with stdin closed so it cannot wait on an inherited
pipe. When `TICKETS_WATCHER_COMMAND_RUN=1`, every y/N prompt is preceded by a
flushed `::tw-input-line::` line so the Tickets app can display and answer it.

### What it does

1. **Compute the next label and check its tag** — `<version>_<build+1>` (build
   first, ship next). Before notes or build/version changes, `create` checks for
   that tag locally and on `origin`. If it exists, an interactive run asks before
   incrementing and checking again. A dry run, `--yes` alone, and
   `build_self_contained = true` stop with a clear error on a conflict. Use
   `--bump-if-tagged` to opt into an automatic catch-up; it also works with
   `--yes`. An origin lookup failure logs a warning and continues with the local
   check.
   Set `versioning = semver` to bump the version's last segment instead of a
   build counter (e.g. `0.1.6` → `0.1.7`) — see
   [`docs/CREATE_RELEASE_COMMAND.md`](docs/CREATE_RELEASE_COMMAND.md#versioning-modes).
   Set `semver_patch_max = 10` to roll over after patch 10 (for example,
   `1.7.10` → `1.8.0`); this setting applies only in semver mode.
2. **Ensure release notes** (skipped with `--internal`) — if `en.json` is missing
   for the shipping label, author it headlessly via
   `codex exec --dangerously-bypass-approvals-and-sandbox`; abort if it still
   doesn't appear.
3. **Bump the build**, then **translate** (unless `english_only`), then **build**.
   With `bump_version_name = true`, full releases also bump the version name.
   If build fails, the build counter is rolled back automatically. Set
   `build_self_contained = true` when the project's `build` bat already does its
   own bump/translate/rollback (a monolithic release script) — `create` then only
   reads `version_get`/`build_get` for the label and just calls `build`.
4. **Publish** — one interactive gate per configured channel. `publish` (and
   `publish_platform`) can be a comma-separated list to gate several targets from
   the same release, e.g. a website upload and a Play Store upload
   (`Publish <label> to <platform>? [y/N]` per channel). Decline a channel to skip
   it; declining/omitting all of them stops after the build (no commit, no tag).
5. **Commit + tag** — `RELEASE (<scope>): <label>` (or `INTERNAL (...)`).
6. **GitHub Release** (optional gate, only after step 5 runs) — with a
   `[GitHubRelease]` section enabled, asks to create a GitHub Release for the
   just-pushed tag and upload its assets. See "Publish a GitHub Release" below.

### `release_create.ini`

Only per-project differences need to be set; everything else uses conventional
defaults (see `examples/release_create.ini`):

```ini
[Release]
scope = app                          ; commit scope
publish_platform = Google Play Store ; named in the publish prompt (comma-list for multiple channels)
; notes_dir = release_notes          ; optional overrides shown with defaults
; en_file = en.json
; label_format = {version}_{build}
; notes_label_format = {version}_{build}  ; defaults to label_format; set when the notes folder must differ
; versioning = build                      ; build (counter) or semver (bump version's last segment)
; semver_patch_max = 10              ; optional; semver only, roll over after this patch number
; english_only = false
; build_self_contained = false       ; true => build bat owns bump/translate/rollback itself
; bump_version_name = false          ; full releases also bump the version name

[Bats]
; All paths relative to the project root; omit a line to keep the default.
; version_get / build_get / build_increment / build_decrement / translate / build
; publish has NO default — set it to enable publish + commit + tag, omit to build-and-stop.
; Comma-separate for multiple gated channels, paired by position with publish_platform.
publish = tools/publish_release.bat
```

The legacy publish invocation (`release-tool <file> <config> ...`) is unchanged
and continues to work exactly as before.

## Publish a GitHub Release (`github-release` subcommand)

Creates a GitHub Release for an existing tag and attaches asset files, via the
`gh` CLI (`gh auth login` once, no other runtime dependency). See
[`docs/GITHUB_RELEASE_COMMAND.md`](docs/GITHUB_RELEASE_COMMAND.md) for full usage.

```bash
release-tool github-release v1.7.5 target\fmanSetup.exe \
    --repo OWNER/NAME --notes-json release_notes\1.7.5_3\en.json
```

Re-running against a tag that already has a release re-uploads the assets
(`gh release upload ... --clobber`) instead of failing. It's also available as an
opt-in gate inside `create` via a `[GitHubRelease]` section in `release_create.ini`
(`enabled`, `assets`, `repo`, `tag_format`, `title_format` — see
`examples/release_create.ini`).

Network errors trigger one remote-state check and a safe retry; if publishing still
fails, the error includes a command to publish the existing build without rebuilding.

## Build and upload an Android APK (`android` subcommand)

Bumps the build number in `pubspec.yaml`, runs the Flutter build, verifies the
APK, and uploads it under a fixed remote name so the download URL never changes.
After the APK, it uploads `<remote_filename>.json` with the version data used by
the app downloads webpage.
Replaces the per-project bat chains and their bundled `rclone.exe`. See
[`docs/ANDROID_COMMAND.md`](docs/ANDROID_COMMAND.md) for full usage.

```bash
# Release build: bump, build, verify, upload
release-tool android tools\android_release.ini --project-root .

# Debug build: no bump, uploads as <name>-debug.apk
release-tool android tools\android_release.ini --project-root . --debug
```

If the build fails, the bump is rolled back. Configuration reuses the `[FTP]` and
`[OldFileHandling]` sections above plus an optional `[Build]` section — see
`examples/android_release.ini`.

Not just Flutter: `version_file_format` selects where the build number lives —
`pubspec` (default), `gradle_kts`, `gradle_groovy` or `toml` — so Gradle projects
bump their `versionCode` the same way.

Seven projects have been migrated off their bundled `rclone.exe` bat chains —
see [`docs/ANDROID_MIGRATION.md`](docs/ANDROID_MIGRATION.md) for their configs
and the behavior changes involved.

## Publish an npm package (`npm` subcommand)

Packs the package, inspects the packed file, asks, uploads exactly that file and proves
that it arrived. By default it only stages: nobody can install the version until
a maintainer approves it with 2FA. See [`docs/NPM_COMMAND.md`](docs/NPM_COMMAND.md) for
full usage and for testing without a live publish.

```bash
# Check everything, upload nothing
release-tool npm tools/npm_release.ini --project-root . --dry-run

# Full run against a registry on this computer
release-tool npm tools/npm_release.ini --project-root . --rehearse http://127.0.0.1:4873/

# Release (always asks, there is no --yes)
release-tool npm tools/npm_release.ini --project-root .
```

It needs the npm CLI (`npm login` once). Configuration is `examples/npm_release.ini`.

## Sign and package macOS artifacts (`mac-sign` and `mac-package`)

Use `mac-package` for a raw command-line binary that needs a signed installer
`.pkg`. Use `mac-sign` for an `.app` bundle or `.dmg` image that a build tool has
already produced. Both notarize, staple, and verify their output; publishing
remains a separate command.
See [`docs/MAC_PACKAGE_COMMAND.md`](docs/MAC_PACKAGE_COMMAND.md) and
[`docs/MAC_SIGN_COMMAND.md`](docs/MAC_SIGN_COMMAND.md) for setup and configuration.

```bash
# Build a signed installer package from a raw CLI binary
release-tool mac-package dist/mytool tools/mac_package.ini --project-root .
release-tool mac-package dist/mytool tools/mac_package.ini --project-root . --dry-run

# Sign an app bundle, then the disk image built from it
release-tool mac-sign target/fman.app --entitlements src/sign/mac/entitlements.plist
release-tool mac-sign target/fman.dmg
release-tool mac-sign target/fman.dmg --dry-run
```

The build-number bump is also available on its own, for projects that build
through another script:

```bash
release-tool bump-build ..\pubspec.yaml              # 1.0.0+2 -> 1.0.0+3
release-tool bump-build ..\pubspec.yaml --decrement  # rollback
```

## Upload a directory tree (`sync` subcommand)

Mirrors a local directory to an FTP remote, creating remote directories as
needed — the replacement for the `rclone copy <dir> ftp-remote:` bat calls, and
the last thing that kept a bundled `rclone.exe` around. See
[`docs/SYNC_COMMAND.md`](docs/SYNC_COMMAND.md) for full usage.

```bash
release-tool sync tools\sync_releases.ini --project-root .

# List what would be uploaded, without connecting
release-tool sync tools\sync_releases.ini --project-root . --dry-run
```

Configuration reuses the `[FTP]` section above plus a `[Sync]` section
(`local_dir`, `exclude`, `skip_unchanged`) — see `examples/sync_config.ini`.
Unchanged files are skipped by comparing **size only**: plain FTP has no
modification time that is reliable across servers, so a file edited without
changing its length is not re-uploaded. Set `skip_unchanged = false` when that
matters. Nothing on the remote is ever deleted.

## How projects use it

release-tool uploads over FTP itself. Builds, store uploads and GitHub Releases run
through the project's own scripts or other CLIs, which release-tool starts in order.
These setups are in use today, with names replaced:

| Project type | Commands | Ships to |
|---|---|---|
| [Windows desktop app](#windows-desktop-app) | `create`, `<file> <config>`, `sign` | Website (FTP), GitHub |
| [Command-line tool](#command-line-tool) | `create` | GitHub |
| [Browser or mail extension](#browser-or-mail-extension) | `create` | GitHub |
| [Flutter app](#flutter-app-on-a-website-and-google-play) | `create`, `<file> <config>` | Website (FTP), Google Play |
| [Android APK download](#android-apk-download) | `android` | Fixed download URL (FTP) |
| [Windows build of a Flutter app](#windows-build-of-a-flutter-app) | `bump-build`, `<file> <config>` | Website (FTP) |
| [macOS app](#macos-app) | `mac-sign`, `github-release` | GitHub |
| [iOS app](#ios-app) | `ios` | TestFlight, App Store |

Projects that use `create` keep a small launcher next to their config, so a release is
one command: `tools\release_create.bat`. It changes into the release-tool checkout and
passes `--project-root`; copy it from
[`examples/release_create.bat`](examples/release_create.bat). Some launchers also pass
`--yes`, which publishes, commits, tags and pushes without asking.

### Windows desktop app

Builds an installer, uploads it to the website, tags the release and attaches the same
installer to a GitHub Release.

```ini
[Release]
scope = app
versioning = semver
publish_platform = Website

[Bats]
build_increment = tools/version_increment.bat
build_decrement = tools/version_decrement.bat
publish = tools/publish_release.bat

[GitHubRelease]
enabled = true
assets = release/MyAppSetup.exe
repo = OWNER/NAME
```

`publish_release.bat` reads the previous version from `tools/previous_version.txt`
(written by `create`) and calls release-tool again for the upload:

```bash
release-tool release\MyAppSetup.exe tools\publish_settings.ini --previous-version 1.4.2
```

The installer is signed during that upload with `[PreSigning]`, or earlier by the build
script with `release-tool sign <file> <profile>`.

### Command-line tool

Ships only on GitHub. Without a `publish` line, `create` skips the publish prompt and
goes straight to commit, tag and GitHub Release.

```ini
[Release]
scope = cli
versioning = semver
english_only = true

[Bats]
build_increment = tools/version_increment.bat
build_decrement = tools/version_decrement.bat

[GitHubRelease]
enabled = true
assets = dist/mytool.exe
repo = OWNER/NAME
```

### Browser or mail extension

Same as the command-line tool, but the build writes the version into the file name.
`{label}` in `assets` resolves to the release label:

```ini
[GitHubRelease]
enabled = true
assets = web-ext-artifacts/my-extension-{label}.xpi
repo = OWNER/NAME
```

### Flutter app on a website and Google Play

One build, two publish channels. Each channel has its own prompt and can be declined.

```ini
[Release]
scope = app
publish_platform = Website, Google Play
notes_dir = assets/release-notes
notes_label_format = {build}
build_self_contained = true

[Bats]
build = tools/build_release.bat
publish = tools/publish_website.bat, tools/publish_play.bat
```

- `publish_website.bat` calls `release-tool <file> <config>` for the FTP upload.
- `publish_play.bat` calls a separate uploader that sends the App Bundle through the
  Google Play Developer API. release-tool has no Play Store code: the bat chooses the
  track (for example `internal` or `production`), and a non-zero exit code stops the
  release.
- `notes_label_format = {build}` names the notes folder after the build number, because
  the Play uploader looks notes up that way. See
  [`docs/NOTES_LABEL_FORMAT.md`](docs/NOTES_LABEL_FORMAT.md).

### Android APK download

For apps distributed outside a store. `release-tool android` bumps, builds and uploads
in one step, always to the same URL. A standard Flutter project needs no `[Build]`
section:

```ini
[FTP]
profile = my-server
remote_filename = myapp.apk

[OldFileHandling]
policy = delete
```

A Gradle project adds its build command, APK path and version file:

```ini
[Build]
command = cmd /c call tools\build_android.bat
apk = build/outputs/apk/release/myapp-release.apk
version_file = build.gradle
version_file_format = gradle_groovy
```

See [`docs/ANDROID_COMMAND.md`](docs/ANDROID_COMMAND.md).

### Windows build of a Flutter app

A project script without `create`: bump the build number, build the installer, upload it.

```bash
release-tool bump-build pubspec.yaml
# The project's own build runs here. If it fails, undo the bump and stop:
#   release-tool bump-build pubspec.yaml --decrement
release-tool release\MyAppSetup.exe tools\windows_release.ini
```

### macOS app

Sign the app first, then build the disk image from it and sign that too. The last step
attaches the image to the release of an existing tag.

```bash
release-tool mac-sign target/MyApp.app
# The project's own script builds target/MyApp.dmg here
release-tool mac-sign target/MyApp.dmg
release-tool github-release 1.4.3 target/MyApp.dmg --repo OWNER/NAME
```

See [`docs/MAC_SIGN_COMMAND.md`](docs/MAC_SIGN_COMMAND.md).

### iOS app

```ini
[IOS]
beta_manifest = store/ios/beta.json
store_manifest = store/ios/manifest.json
expectations = store/ios/artifact_expectations.json
build = archive
testflight = dry-run
```

The default stays at `dry-run`; a real upload is requested per run with
`--testflight upload` or `--appstore upload`. The upload itself is done by
`apple-updater`. See [iOS release flow](#ios-release-flow-ios-macos).

## Development

Run tests:
```bash
tools\run_tests.bat              # unit tests
tools\run_integration_tests.bat  # integration tests (Windows: exercises .bat calls)
```

## License

MIT

## iOS release flow (`ios`, macOS)

```bash
release-tool ios <app>/tools/release_create_ios.ini --project-root <app> --updater-dir <apple-appstore-app-updater> [--profile NAME] [--dry-run] [--build none|simulator|archive] [--testflight off|dry-run|upload | --appstore dry-run|upload] [--skip-checks]
```

For an App Store archive with a profile and store manifest, the workflow runs
`apple-updater store submission` before building. It requires an editable matching iOS draft.
`--appstore dry-run` previews changes. With `--appstore upload`, the updater asks for approval
for each change configured under `submission` in the private profile. Missing fields without
configuration generate warnings. When a sibling `privacy.json` exists, App Store archives
also lint the questionnaire before building and compare it with the inspected archive.
Missing answers or pending owner review leave publication outstanding. Malformed files
fail lint. After a successful real upload, the updater offers a separate approved draft
sync for confirmed answers. A failed sync leaves the binary delivered. Use the updater's
`store privacy --status` before App Review. An Admin publishes in App Store Connect.
TestFlight skips these checks and dry runs never synchronize privacy.

Runs the app's check scripts, lints the beta/store manifests with `apple-updater`, builds
(`build_ios.sh simulator` + launch smoke, or `build_ios.sh archive`), inspects the archive and
hands delivery to `apple-updater testflight upload` or `apple-updater store upload`. The INI holds only an `[IOS]` section;
unknown keys and other sections are refused. `--yes`, `-y` and `--internal` are refused: the
flow never auto-confirms, never touches Git, never runs publish bats or other platform builds.
A build refuses inherited `DART_DEFINES`, `FLUTTER_TARGET` or `EXTRA_*` options, and a real
upload is refused when `CI` or `TICKETS_WATCHER_COMMAND_RUN` is set.
A real upload also needs `build = archive` in the same run, so an older archive is never sent.
Configured checks, build and smoke scripts must be `.sh` files. A name that points at publishing
or another platform (`release_create`, `build_release`, `publish`, `deploy`, `upload`, `android`,
`windows`, `website`, `ftp`, `push`) is refused. apple-updater is run as
`<updater-dir>/.venv/bin/apple-updater`, never through `uv run`, which can create or sync an
environment even with `--frozen --offline --no-sync`. A missing entry point stops the run.
Each `build = archive` run archives into its own fresh
`build/ios/archives/<run id>/Runner.xcarchive`, the only place `build_ios.sh` accepts. The run ID
is generated here, and inspection and upload use exactly that path. `build = none` only inspects
the newest finished run (`COMPLETE`) as a diagnostic and never reaches a TestFlight step. The
updater entry point must resolve inside its checkout.
A real upload asks for its own approval in the terminal. `--dry-run` only runs the read-only lint.
