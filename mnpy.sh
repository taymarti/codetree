#!/bin/ksh

SCRIPT=${.sh.file}
if [[ -z "${SCRIPT}" ]]; then
  SCRIPT=${BASH_SOURCE}
  if [[ -z "${SCRIPT}" ]]; then
    echo "Error: This file must be executed or sourced from ksh or bash"
  fi
fi

export MONOPOLY_GIT_ROOT=$(realpth $(dirname "${SCRIPT}"))
source ${MONOPOLY_GIT_ROOT}/admin/monopoly/config.sh