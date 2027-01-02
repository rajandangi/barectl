#!/bin/sh
# shellcheck shell=sh
# Ubuntu's own automatic updates, set through the package's debconf answer and its
# dpkg-reconfigure. Barectl installs only the exact reviewed package transaction and keeps
# two files of its own: which updates install, and when Ubuntu's timer starts them
# (docs/security-native-design.md#automatic-ubuntu-updates).
set -eu
reported=0
reloaded=0
temporary=
result() { reported=1; printf 'barectl-result %s\n' "$1"; }
refused() { result "{\"class\":\"refused\",\"reason\":\"$1\"}"; exit 1; }
finish() {
  status=$?
  if [ "$reported" -eq 0 ] && [ "$status" -ne 0 ]; then
    result '{"class":"partial","reason":"automatic_updates_failed"}'
  fi
  settle_runtimes
  rm -f -- "$0" ${temporary:+"$temporary"}
}
trap finish EXIT
trap 'result "{\"class\":\"timed_out\"}"; exit 3' TERM
stage() { printf 'barectl-stage %s\n' "$1"; }
# RESTART_RUNTIME_MASTERS
# A systemd reload leaves the PHP masters without status (docs/runtimes.md).
settle_runtimes() {
  [ "$reloaded" -eq 1 ] || return 0
  reloaded=0
  restart_runtime_masters
}

state=${1:?state}
expected=${2:?precondition digest}
roots=${3:-}
guard=${4:-}
versioned=${5:?versioned package}
# Empty when updates are turned off and the package is already gone.
version=${6?version}
settings=${7:-}
updates_content=${8:-}
timer_content=${9:-}

# SECURITY_DIGEST_FUNCTIONS

[ "$(id -u)" = 0 ] || refused privilege
os_id=$(sed -n 's/^ID=//p' /etc/os-release | tr -d '"')
os_version=$(sed -n 's/^VERSION_ID=//p' /etc/os-release | tr -d '"')
[ "$os_id" = ubuntu ] && [ "$os_version" = 26.04 ] || refused platform
apt --version | grep -Eq '^apt 3\.2\.' || refused platform
dpkg --version | grep -Eq "version 1\.23\." || refused platform
systemctl --version | grep -Eq '^systemd 259([ .(]|$)' || refused platform
case $(uname -m) in x86_64|aarch64) ;; *) refused platform ;; esac
[ "$(df -B1 --output=avail / | tail -1)" -ge 536870912 ] || refused headroom

stage preflight
[ "$(precondition_digest)" = "$expected" ] || refused evidence

if [ -n "$roots" ]; then
  [ -n "$guard" ] || refused evidence
  stage install
  before=$(sha256sum /var/lib/dpkg/status | cut -d' ' -f1)
  status=0
  # shellcheck disable=SC2086
  output=$(BARECTL_DPKG_STATUS="$before" DEBIAN_FRONTEND=noninteractive apt-get -q -y \
    --no-remove -o APT::Install-Recommends=0 -o APT::Install-Suggests=0 \
    -o APT::Get::Fix-Missing=0 -o DPkg::Lock::Timeout=0 \
    -o "DPkg::Pre-Install-Pkgs::=$guard" \
    -o "DPkg::Tools::Options::barectl_package_guard()::Version=3" \
    install $roots 2>&1 </dev/null) || status=$?
  printf '%s\n' "$output" | tail -c 120000
  after=$(sha256sum /var/lib/dpkg/status | cut -d' ' -f1)
  if [ "$after" = "$before" ]; then
    printf '%s\n' "$output" | grep -q '^barectl-guard: refused ' \
      && refused automatic_updates_package
    case "$output" in *'Could not get lock'*) refused apt_active ;; esac
    refused automatic_updates_package
  fi
  admitted=$(printf '%s\n' "$output" | grep -cx 'barectl-guard: admitted')
  [ "$status" -eq 0 ] && [ "$admitted" -eq 1 ] || refused automatic_updates_package
  # A package's maintainer script may reload systemd.
  reloaded=1
else
  [ -z "$guard" ] || refused evidence
fi

stage configure
partial() { result "{\"class\":\"partial\",\"reason\":\"$1\"}"; exit 2; }
updates_file=@UPDATES_FILE@
timer_file=@TIMER_FILE@
timer=apt-daily-upgrade.timer
timer_is() { [ "$(systemctl show "$timer" -p "$1" --value)" = "$2" ]; }
holds() { # file content
  if [ -z "$2" ]; then [ ! -e "$1" ] && [ ! -L "$1" ]; return; fi
  printf '%s' "$2" | base64 -d | cmp -s - "$1"
}
publish() { # file content; an empty content removes the file
  if [ -z "$2" ]; then rm -f -- "$1"; return; fi
  directory=$(dirname "$1")
  [ -d "$directory" ] || install -d -m 0755 "$directory" || return 1
  # Neither APT nor systemd reads a name that starts with a dot.
  temporary=$(mktemp "$directory/.barectl.XXXXXX") || return 1
  printf '%s' "$2" | base64 -d >"$temporary" || return 1
  chmod @FILE_MODE@ "$temporary" && sync "$temporary" && mv -fT -- "$temporary" "$1" || return 1
  temporary=
}
set_timer() {
  if holds "$timer_file" "$timer_content" && timer_is NeedDaemonReload no; then
    [ "$state" = off ] || timer_is ActiveState active || systemctl start "$timer"
    return
  fi
  publish "$timer_file" "$timer_content" || return 1
  [ -n "$timer_content" ] || rmdir -- "$(dirname "$timer_file")" 2>/dev/null || true
  reloaded=1
  systemctl daemon-reload || return 1
  # Without this stamp the next start would install updates at once
  # (docs/security-native-design.md#automatic-ubuntu-updates).
  touch /var/lib/systemd/timers/stamp-"$timer" || return 1
  if [ "$state" = on ]; then systemctl restart "$timer"; return; fi
  # systemd cannot restart a timer that is masked or whose service is: neither starts a run.
  timer_is LoadState masked || systemctl try-restart "$timer" || ! timer_is ActiveState active
}
set_list_timer() {
  systemctl is-active --quiet apt-daily.timer || systemctl start apt-daily.timer
}
set_periodic() {
  enabled=$1
  source=/usr/share/unattended-upgrades/$2
  [ -f "$source" ] || return 1
  # The package's config script reads the current file before asking its question, so use the
  # package's own shipped file first; otherwise a noninteractive reconfigure cannot change it.
  ucf --three-way --debconf-ok "$source" /etc/apt/apt.conf.d/20auto-upgrades >/dev/null 2>&1 \
    || return 1
  printf '%s\n' \
    "unattended-upgrades unattended-upgrades/enable_auto_updates boolean $enabled" \
    | debconf-set-selections || return 1
  # Its maintainer script reloads systemd.
  reloaded=1
  DEBIAN_FRONTEND=noninteractive DEBCONF_NONINTERACTIVE_SEEN=true \
    dpkg-reconfigure -f noninteractive unattended-upgrades >/dev/null 2>&1
}
# Each step leaves Ubuntu's updates on, so a stop partway never turns them off unseen: turning
# on starts with Ubuntu's own setting and turning off ends with it.
if [ "$state" = on ]; then
  set_periodic true 20auto-upgrades || partial automatic_updates_configure
  publish "$updates_file" "$updates_content" || partial automatic_updates_schedule
  set_timer || partial automatic_updates_schedule
  set_list_timer || partial automatic_updates_schedule
elif [ "$state" = off ]; then
  set_timer || partial automatic_updates_schedule
  publish "$updates_file" "" || partial automatic_updates_schedule
  [ -z "$version" ] || set_periodic false 20auto-upgrades-disabled || partial automatic_updates_configure
else
  refused evidence
fi
settle_runtimes

stage verify
present=$(dpkg-query -W -f='${db:Status-Status}' "$versioned" 2>/dev/null || true)
if [ -n "$version" ]; then [ "$present" = installed ]; else [ "$present" != installed ]; fi \
  || partial automatic_updates_package
[ -z "$version" ] \
  || [ "$(dpkg-query -W -f='${Version}' "$versioned" 2>/dev/null || true)" = "$version" ] \
  || partial automatic_updates_package
if ! holds "$updates_file" "$updates_content" || ! holds "$timer_file" "$timer_content"; then
  partial automatic_updates_schedule
fi
periodic_enable=$(apt-config dump \
  | sed -n 's/^APT::Periodic::Enable "\(.*\)";$/\1/p' | tail -n 1)
periodic_lists=$(apt-config dump \
  | sed -n 's/^APT::Periodic::Update-Package-Lists "\(.*\)";$/\1/p' | tail -n 1)
periodic_upgrade=$(apt-config dump \
  | sed -n 's/^APT::Periodic::Unattended-Upgrade "\(.*\)";$/\1/p' | tail -n 1)
if [ "$state" = on ]; then
  interval=1
  [ -z "$timer_content" ] || interval=always
  [ "${periodic_enable:-1}" = 1 ] && [ "$periodic_lists" = 1 ] \
    && [ "$periodic_upgrade" = "$interval" ] \
    || partial automatic_updates_verify
  timer_state=$(systemctl show apt-daily.timer apt-daily-upgrade.timer -p UnitFileState)
  [ "$(printf '%s\n' "$timer_state" | grep -c '^UnitFileState=enabled$')" -eq 2 ] \
    || partial automatic_updates_verify
  if ! systemctl is-active --quiet apt-daily.timer || ! timer_is ActiveState active; then
    partial automatic_updates_schedule
  fi
elif [ -n "$version" ]; then
  [ "$periodic_lists" = 0 ] && [ "$periodic_upgrade" = 0 ] \
    || partial automatic_updates_verify
fi
if [ -z "$roots" ] && [ -n "$settings" ]; then
  [ "$(settings_digest)" = "$settings" ] || partial automatic_updates_settings
fi
result '{"class":"succeeded"}'
