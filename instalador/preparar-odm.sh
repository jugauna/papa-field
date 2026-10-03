#!/bin/bash
# Instala OpenDroneMap en Ubuntu (WSL2), por CPU, con pixi. No usa Docker ni CUDA.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
exec > >(tee -a "$HOME/odm-install.log") 2>&1
echo "inicio $(date -Is)"
if ! command -v curl >/dev/null 2>&1; then
  sudo apt-get update -qq
  sudo apt-get install -y -qq curl ca-certificates
fi
if [ ! -x "$HOME/.pixi/bin/pixi" ]; then
  curl -fsSL https://pixi.sh/install.sh | bash
fi
export PATH="$HOME/.pixi/bin:$PATH"
cd "$HOME/ODM"
pixi install --locked
if [ ! -d "$HOME/ODM/SuperBuild/install" ]; then
  pixi run build
fi
test -d "$HOME/ODM/SuperBuild/install"
echo "listo $(date -Is)"
