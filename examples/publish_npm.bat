@echo off
setlocal
REM npm publish channel. Lives in a project's tools\ folder next to npm_release.ini.
REM Always asks before an upload; there is no flag to skip that. Pass --dry-run to look first.

if not exist "%~dp0config.bat" (
    echo ERROR: tools\config.bat not found. Copy tools\config_example.bat to tools\config.bat and adjust it.
    exit /b 2
)
call "%~dp0config.bat"
if not exist "%RELEASE_TOOL_DIR%\pyproject.toml" (
    echo ERROR: RELEASE_TOOL_DIR in tools\config.bat is not a release-tool checkout: "%RELEASE_TOOL_DIR%"
    exit /b 2
)
cd /d "%RELEASE_TOOL_DIR%"
call uv run python -m release_tool npm "%~dp0npm_release.ini" --project-root "%~dp0.." %*
set "RELEASE_EXIT_CODE=%ERRORLEVEL%"
cd /d "%~dp0"
endlocal & exit /b %RELEASE_EXIT_CODE%
