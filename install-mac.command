#!/bin/bash
# Установка clip-poster на Mac: uv + зависимости в .venv рядом.
set -e
cd "$(dirname "$0")"
if ! command -v uv >/dev/null 2>&1 && [ ! -x "$HOME/.local/bin/uv" ]; then
  echo "Ставлю uv…"
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
export PATH="$HOME/.local/bin:$PATH"
uv sync
[ -f settings.toml ] || cp settings.example.toml settings.toml
uv run clip-poster check || true
echo
echo "Готово. Дальше — README.md, раздел «Вход в аккаунты»."
echo "Команды запускайте в Терминале из этой папки:  cd \"$(pwd)\""
read -n 1 -s -r -p "Нажмите любую клавишу…"
