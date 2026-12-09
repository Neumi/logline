#!/usr/bin/env bash
# Install or update Logline on a Raspberry Pi, Linux or macOS, for the current user.
#
#   curl -fsSL https://raw.githubusercontent.com/Neumi/logline/main/scripts/install.sh | bash
#   … | bash -s -- --service        also start Logline at boot (Linux, systemd)
#   … | bash -s -- --version 0.2.0  a given release instead of the latest
#
# Puts Logline in ~/.local/share/logline (its own Python environment), the command
# `logline` in ~/.local/bin, and a starter setup in ~/logline (kept on updates).
# Needs Python 3.12 or newer, or uv (https://docs.astral.sh/uv/), which brings its own.
set -euo pipefail

REPO="${LOGLINE_REPO:-Neumi/logline}"
PREFIX="${LOGLINE_PREFIX:-$HOME/.local/share/logline}"
BIN="$HOME/.local/bin"
SETUP="${LOGLINE_SETUP:-$HOME/logline}"
VERSION=""
SERVICE=0

while [ $# -gt 0 ]; do
  case "$1" in
    --service) SERVICE=1 ;;
    --version) VERSION="${2#v}"; shift ;;
    -h|--help) sed -n '2,12p' "$0" 2>/dev/null || true; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

say() { printf '\033[1m%s\033[0m\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

# --- what to install: a release wheel, or the main branch if there is no release yet ---
if [ -n "${LOGLINE_PACKAGE:-}" ]; then
  VERSION="local"  # a wheel or requirement given by hand, for testing
elif [ -z "$VERSION" ]; then
  VERSION=$(curl -fsSL "https://api.github.com/repos/$REPO/releases/latest" 2>/dev/null \
    | sed -n 's/.*"tag_name": *"v\{0,1\}\([^"]*\)".*/\1/p' | head -n1 || true)
fi
if [ "$VERSION" = local ]; then
  PKG="$LOGLINE_PACKAGE[serial]"
  say "Installing $LOGLINE_PACKAGE"
elif [ -n "$VERSION" ]; then
  # extras on a URL need the "name[extra] @ url" form
  PKG="logline[serial] @ https://github.com/$REPO/releases/download/v$VERSION/logline-$VERSION-py3-none-any.whl"
  say "Installing Logline $VERSION"
else
  PKG="logline[serial] @ git+https://github.com/$REPO@main"
  say "No release found: installing Logline from the main branch"
fi

# --- a Python environment of its own ---
python_ok() { "$1" -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; }
PY=""
for p in python3.13 python3.12 python3; do
  if command -v "$p" >/dev/null && python_ok "$p"; then PY="$p"; break; fi
done

if command -v uv >/dev/null; then
  uv venv --quiet --allow-existing --python ">=3.12" "$PREFIX"
  uv pip install --quiet --python "$PREFIX/bin/python" --upgrade "$PKG"
elif [ -n "$PY" ]; then
  "$PY" -m venv "$PREFIX" || die "could not create a Python environment (Debian/Raspberry Pi OS: sudo apt install python3-venv)"
  "$PREFIX/bin/pip" install --quiet --upgrade pip
  "$PREFIX/bin/pip" install --quiet --upgrade "$PKG"
else
  die "Logline needs Python 3.12 or newer. Install it, or install uv
  (curl -LsSf https://astral.sh/uv/install.sh | sh) and run this again."
fi

mkdir -p "$BIN"
ln -sf "$PREFIX/bin/logline" "$BIN/logline"
"$BIN/logline" --version

# --- the starter setup, only the first time ---
if [ -f "$SETUP/logline.toml" ]; then
  say "Keeping your setup in $SETUP"
else
  "$BIN/logline" init "$SETUP" >/dev/null
  say "Starter setup in $SETUP"
fi

# --- start at boot (systemd user service) ---
if [ "$SERVICE" = 1 ]; then
  command -v systemctl >/dev/null || die "--service needs systemd (Linux)"
  mkdir -p "$HOME/.config/systemd/user"
  cat > "$HOME/.config/systemd/user/logline.service" <<UNIT
[Unit]
Description=Logline chart plotter
After=network-online.target

[Service]
ExecStart=$BIN/logline run -c $SETUP/logline.toml
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
UNIT
  systemctl --user daemon-reload
  systemctl --user enable --now logline.service
  say "Logline runs as a service: systemctl --user status logline"
  if ! loginctl show-user "$USER" -p Linger 2>/dev/null | grep -q yes; then
    echo "To start it at boot without logging in, run once:  sudo loginctl enable-linger $USER"
  fi
  # serial adapters need the dialout group on Debian and Raspberry Pi OS
  if getent group dialout >/dev/null && ! id -nG | grep -qw dialout; then
    echo "For USB-serial adapters, run once:  sudo usermod -aG dialout $USER  (then log in again)"
  fi
fi

case ":$PATH:" in *":$BIN:"*) ;; *) echo "Add $BIN to your PATH to run \`logline\` directly." ;; esac
cat <<DONE

Try it with a simulated boat:
  logline run -c $SETUP/simulator.toml       then open http://127.0.0.1:5051

On board: edit $SETUP/logline.toml (your instruments), then
  logline run -c $SETUP/logline.toml         open http://<this computer>:5051 on any device

Not for navigation. Docs: https://github.com/$REPO/tree/main/docs
DONE
