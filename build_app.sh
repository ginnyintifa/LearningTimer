#!/bin/bash
# ──────────────────────────────────────────────────────────────────────────────
# Build  Learning Timer.app  for macOS
#
# Run once from the project folder:
#   bash build_app.sh
#
# Output:  dist/Learning Timer.app
# Drag it to your Desktop or /Applications and double-click to launch.
# ──────────────────────────────────────────────────────────────────────────────
set -e
cd "$(dirname "$0")"

echo "📦  Installing PyInstaller..."
uv add --dev pyinstaller

echo ""
echo "🔨  Building Learning Timer.app  (this takes ~30 s)..."
uv run pyinstaller \
    --windowed \
    --name "Learning Timer" \
    --hidden-import matplotlib.backends.backend_tkagg \
    --clean \
    --noconfirm \
    main.py

echo ""
echo "✅  Done!"
echo "   App location:  $(pwd)/dist/Learning Timer.app"
echo "   Drag it to your Desktop or /Applications folder."
