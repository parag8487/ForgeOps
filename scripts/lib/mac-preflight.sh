# SPDX-License-Identifier: Apache-2.0
# shellcheck shell=bash
#
# What a Mac needs before ForgeOps starts on it. Sourced by start-forgeops.sh, and only there.
#
# A Mac has bash 3.2 and the tools of BSD, no package manager, and Docker as an application that somebody has to open once and
# whose terms only a person can accept. None of that is true for Linux, so it is not mixed into the steps for Linux.

is_mac_() { [ "$(uname -s)" = "Darwin" ]; }

# Programs a shell of today may not know yet: Homebrew on Apple processors, and the commands inside Docker Desktop, which are on
# the PATH only after Docker was opened once.
mac_find_programs_() {
  local dir
  for dir in /opt/homebrew/bin /usr/local/bin /Applications/Docker.app/Contents/Resources/bin; do
    case ":$PATH:" in
      *":$dir:"*) ;;
      *) if [ -d "$dir" ]; then PATH="$PATH:$dir"; fi ;;
    esac
  done
  export PATH
}

mac_install_docker_() {
  if [ -d /Applications/Docker.app ]; then
    mac_find_programs_
    return 0
  fi
  if have_ brew; then
    info_ 'installing Docker Desktop with Homebrew'
    brew install --cask docker || true
    mac_find_programs_
  fi
  [ -d /Applications/Docker.app ] || have_ docker || die_ 'Docker is missing.' \
    'Install Docker Desktop, open it once, and run this script again:' \
    '    https://docs.docker.com/desktop/setup/install/mac-install/' \
    'With Homebrew (https://brew.sh) this script installs it by itself.'
}

# Opens Docker Desktop. The first time it asks to accept its terms, which nobody can do for the person at the Mac.
mac_start_docker_() {
  [ -d /Applications/Docker.app ] || return 1
  info_ 'opening Docker Desktop. The first time, it asks you to accept its terms: please do, this waits for it'
  open -a Docker >/dev/null 2>&1
}

mac_install_python_() {
  if have_ brew; then
    info_ 'installing Python with Homebrew'
    brew install python@3.13 >/dev/null 2>&1 || brew install python@3.12 >/dev/null 2>&1 || true
    mac_find_programs_
  fi
}
