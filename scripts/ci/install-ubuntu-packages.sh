#!/usr/bin/env bash
set -euo pipefail

# The hosted Ubuntu 24.04 image lists its archives in ubuntu.sources.
# Ignore the runner's third-party repositories for both update and install.
empty_sources_dir=$(mktemp -d)
trap 'rmdir "$empty_sources_dir"' EXIT
apt_sources=(
  -o Dir::Etc::sourcelist=/etc/apt/sources.list.d/ubuntu.sources
  -o Dir::Etc::sourceparts="$empty_sources_dir"
)
sudo apt-get "${apt_sources[@]}" update
sudo apt-get "${apt_sources[@]}" install -y "$@"
