# `release-tool npm` — publish an npm package

Packs a package, inspects the packed file, asks, uploads exactly that file once and
then proves that it arrived. It runs the **npm CLI**, which owns the login and 2FA.

A published version can never be replaced, and a public one can be copied by anyone
within seconds. So this command always asks a person, and by default it only
**stages**: nobody can install the version until a maintainer approves it with 2FA.

## Prerequisites

- Node.js and npm on `PATH`. Staging needs npm 11.15 or newer (`npm install --global npm@11`)
  and Node 22.14 or newer.
- Logged in once with `npm login`. The login must be in your user `.npmrc`; a project
  `.npmrc` is not read for uploads.

## Usage

```bash
# Look: pack what is there, check it against npmjs, upload nothing
release-tool npm tools/npm_release.ini --project-root . --dry-run

# Rehearse: the complete run against a registry on this computer
release-tool npm tools/npm_release.ini --project-root . --rehearse http://127.0.0.1:4873/

# Release
release-tool npm tools/npm_release.ini --project-root .
```

| Argument | Meaning |
|---|---|
| `config` | Path to the INI (see `examples/npm_release.ini`) |
| `--project-root` | Folder `package_dir` resolves against (default: cwd) |
| `--dry-run` | Runs no package script and uploads nothing. Registry problems that stop a real run are only warnings, but npm's own dry run at the end can still fail, for example when the version exists |
| `--rehearse URL` | Uses the registry at `http://127.0.0.1:<port>/` instead of npmjs. No other address is accepted |
| `--first-publish` | Confirms that the package name is new on npmjs. Needs `mode = direct` |
| `--verbose` | Debug logging |

`--yes`, `-y` and `--internal` are refused. A real upload also needs an interactive
terminal and is refused when `CI` or `TICKETS_WATCHER_COMMAND_RUN` is set.

## Configuration

The INI holds only `[Npm]`. Unknown keys and other sections are refused.

| Key | Default | Meaning |
|---|---|---|
| `access` | — (**required**) | `public` or `restricted`: who can see the package. For an existing scoped package it must match what npmjs says, so a release does not change it |
| `package_dir` | `.` | Folder with `package.json`. In a monorepo use one INI per package |
| `mode` | `stage` | `stage` waits for approval on npmjs; `direct` is live at once |
| `tag` | `latest` | The dist-tag. A prerelease such as `2.0.0-rc.1` needs another one, such as `next` |

## What it does

1. **Check** `package.json`, the npm version, the login and the registry. It stops when
   the version already exists or is already staged, `latest` would move back to an older
   version, the visibility differs from `access`, or the name is new and
   `--first-publish` is missing.
2. **Pack** with `npm run prepublishOnly` (if the package has it) and `npm pack`, which
   runs `prepack` and `prepare`. Put the build into `prepack`, so every release is built
   freshly. `publish` and `postpublish` scripts do not run.
3. **Inspect** the packed file. It stops on files that usually hold a secret (`.env`,
   `*.pem`, `*.pfx`, ...), on `workspace:`, `file:`, `link:`, `portal:` or `catalog:`
   dependencies, and on `package.json` settings that npm would obey instead of the INI
   (`tag`, or a `publishConfig` that differs). It warns when `main`, `types`, `bin` or
   `exports` name a file that is not in the package. The secret check only knows file
   names; it does not read contents.
4. **Ask**, showing name, version, registry, account, access, tag and every packed file.
   Then check the registry, the account and the file once more.
5. **Upload** that file once. The registry is fixed on the command line, where it wins over
   every `.npmrc`, environment variable and `publishConfig`.
6. **Prove it.** The registry must show the version with the digest of the inspected
   file (and the same tag, when staged). That also settles an upload whose answer got
   lost. Without proof the command fails and says how to check. It never uploads a second
   time by itself.

### Approving a staged version

The command prints these commands with the stage ID and the registry filled in:

```bash
npm stage download <id>   # inspect it
npm stage approve <id>    # release it, asks for 2FA
npm stage reject <id>     # discard it, asks for 2FA
```

The *Staged Packages* tab on npmjs.com does the same. The tag of a staged version cannot be
changed: reject it and stage it again.

### The first version of a new package

Staging a name that npmjs does not know publishes a **public** `0.0.0-stage` placeholder
right away. So the first version must be published with `mode = direct` and
`--first-publish`. Switch back to `stage` afterwards and drop the flag.

## Testing without publishing

1. `--dry-run` also works when you are not logged in; it then only warns. It reads from
   npmjs and ends with npm's own dry run.
2. `--rehearse` runs everything except the question, including your scripts and the upload,
   against a local [Verdaccio](https://verdaccio.org/) registry (7.2 needs Node 24):

   ```bash
   npx verdaccio@7 --config verdaccio.yaml --listen 127.0.0.1:4873
   npm login --registry=http://127.0.0.1:4873/
   release-tool npm tools/npm_release.ini --project-root . --rehearse http://127.0.0.1:4873/
   ```

   A `verdaccio.yaml` that is enough:

   ```yaml
   storage: ./storage
   auth:
     htpasswd: { file: ./htpasswd }
   packages:
     '**': { access: $all, publish: $authenticated }
   flags:
     stage: true
   ```

   `npm login` creates the account on Verdaccio: make up a name and a password, and do not
   reuse your npmjs password. The address must be your own registry, not a proxy or tunnel
   that forwards to another one.

Your package scripts are trusted code. A script that itself runs `npm publish` would
still publish, also during a rehearsal. `--dry-run` runs none of them.

## Using it from the `create` workflow

This fits a project whose package is in the project root. The version bats below change the
`package.json` there, so with another `package_dir` they would raise the wrong version.

Copy `examples/publish_npm.bat` and `examples/npm_version_*.bat` to `tools/` and add them to
`release_create.ini`. Like `release_create.bat`, the publish bat reads `RELEASE_TOOL_DIR`
from `tools/config.bat` (see "Setup per project" in
[`CREATE_RELEASE_COMMAND.md`](CREATE_RELEASE_COMMAND.md)).

```ini
[Release]
versioning = semver
english_only = true
publish_platform = npm

[Bats]
build = tools/build.bat
version_get = tools/npm_version_get.bat
build_increment = tools/npm_version_increment.bat
build_decrement = tools/npm_version_decrement.bat
publish = tools/publish_npm.bat
```

`examples/npm_version_*.bat` read and change the version in `package.json` and
`package-lock.json`. They fit plain versions such as `1.4.2`, not prereleases, and not
`semver_patch_max`: they always raise the last number.

- `build` is required by `create`. The package itself is built by `prepack`, so this bat
  can run the tests.
- There are two questions. `create` asks `Publish <label> to npm?`; no skips npm and goes on
  to the commit and the tag. Then this command asks about the exact package; no stops
  `create` before the commit and the tag.
- `create --yes` answers its own questions (publish, commit, tag, push), never this one.
- When this command stops, the version stays raised. Read the message first: after an
  unclear upload, check the registry with the command it prints. Then finish with
  `tools\publish_npm.bat` if nothing arrived, and commit and tag yourself.
- With `mode = stage`, `create` commits and tags while the version still waits for approval.

## Exit codes

`0` published, staged, rehearsed or dry run done; `1` refused, declined, failed or outcome
unknown; `2` configuration error; `130` cancelled (Ctrl-C).
