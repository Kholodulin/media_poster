@echo off
chcp 65001 >nul
rem Установка clip-poster на Windows: uv + зависимости в .venv рядом.
cd /d "%~dp0"
where uv >nul 2>nul
if errorlevel 1 (
  echo Ставлю uv...
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  set "PATH=%USERPROFILE%\.local\bin;%PATH%"
)
uv sync
if errorlevel 1 goto fail
if not exist settings.toml copy settings.example.toml settings.toml >nul
uv run clip-poster check
echo.
echo Готово. Дальше - README.md, раздел "Вход в аккаунты".
echo Команды запускайте в PowerShell из этой папки:  cd "%cd%"
pause
exit /b 0
:fail
echo Установка не удалась - пришлите этот текст тому, кто дал программу.
pause
exit /b 1
