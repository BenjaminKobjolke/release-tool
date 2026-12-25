@echo off
REM version_get for `release-tool create` with versioning = semver: prints 1.2.3.
REM Copy to the project's tools\ folder, next to publish_npm.bat.
cd /d "%~dp0.."
node -p "require('./package.json').version"
exit /b %ERRORLEVEL%
