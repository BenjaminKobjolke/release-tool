@echo off
REM build_increment for `release-tool create`: 1.2.3 becomes 1.2.4, without a git tag.
cd /d "%~dp0.."
call npm version patch --no-git-tag-version --ignore-scripts
exit /b %ERRORLEVEL%
