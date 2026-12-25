@echo off
REM build_decrement for `release-tool create`: undoes npm_version_increment.bat after a
REM failed build. Only for plain versions; 1.2.0 has no patch to take back.
setlocal
cd /d "%~dp0.."
set "PREVIOUS="
for /f "usebackq delims=" %%v in (`node -p "const v = require('./package.json').version.split('.'); v[2] -= 1; v.join('.')"`) do set "PREVIOUS=%%v"
if not defined PREVIOUS (
    echo ERROR: cannot read the version from package.json
    exit /b 1
)
call npm version "%PREVIOUS%" --no-git-tag-version --ignore-scripts
exit /b %ERRORLEVEL%
