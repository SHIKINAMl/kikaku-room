#!/usr/bin/env bash
# 企画ルームを動かす準備（WSLのUbuntu、Ubuntu、Debian用）。何度実行しても大丈夫
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

die() { echo "❌ $*" >&2; exit 1; }
[ "$(id -u)" -ne 0 ] || die "sudoを付けずに実行してください。必要なところだけ、パスワードを聞きます。"
command -v apt-get >/dev/null || die "UbuntuかDebianで実行してください。"
[ "$(uname -m)" = x86_64 ] || [ "$(uname -m)" = aarch64 ] || die "64ビットのPCが必要です（今は $(uname -m)）。"

if grep -qi microsoft /proc/version 2>/dev/null; then
  case "$PWD" in /mnt/*) die "Windows側のフォルダでは動きが遅くなります。「cd ~」のあとで git clone からやり直してください。" ;; esac
  if [ "$(ps -p 1 -o comm= | tr -d ' ')" != systemd ]; then
    if ! grep -q '^systemd *= *true' /etc/wsl.conf 2>/dev/null; then
      printf '\n[boot]\nsystemd=true\n' | sudo tee -a /etc/wsl.conf >/dev/null
    fi
    die "WSLの設定を変えました。PowerShellで「wsl --shutdown」を実行し、Ubuntuを開き直してから、もう一度 ./install.sh を実行してください。"
  fi
fi

case "$(readlink -f "$(command -v docker || true)" 2>/dev/null || true)" in
  /mnt/wsl/*) die "Docker Desktopにつながっています。Docker Desktopの Settings → Resources → WSL integration で、このUbuntuをオフにし、「wsl --shutdown」のあとでもう一度実行してください。" ;;
esac
# コマンドだけあって、本体（docker.service）がないこともある
if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1 || ! systemctl cat docker.service >/dev/null 2>&1; then
  echo "Dockerを入れます（数分かかります。WSLの警告が出ても、そのまま待ってください）"
  command -v curl >/dev/null || { sudo apt-get update -q; sudo apt-get install -yq curl; }
  file=$(mktemp)
  curl -fsSL https://get.docker.com -o "$file"   # Docker公式の導入プログラム
  sudo sh "$file"
  rm -f "$file"
fi
sudo systemctl enable --now docker
grep -qw docker <<< "$(id -nG)" || sudo usermod -aG docker "$USER"

chmod +x tools/room
sudo ln -sf "$PWD/tools/room" /usr/local/bin/room
echo
echo "✅ 準備ができました。次の順に実行してください。"
echo "   room config   （鍵を設定）"
echo "   room check    （確認と招待URL）"
echo "   room start    （起動）"
