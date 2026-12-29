#!/bin/sh
set -eu

installed_config="$1"
config_path="$2"
destdir="${DESTDIR:-}"

source_path="${destdir}${installed_config}"
target_path="${destdir}${config_path}"

if [ ! -e "${target_path}" ]; then
    install -D -m 0644 "${source_path}" "${target_path}"
fi
