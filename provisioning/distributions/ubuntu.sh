#!/bin/sh
# /etc/profile.d/crowsl-ubuntu.sh sorts before Ubuntu's update-motd.sh.
# Mark MOTD as handled by CroWSL, without changing PAM, user files, or updates.
# This must run in the parent shell: the header itself runs in a subshell.
if [ -r /etc/os-release ] && ( . /etc/os-release; [ "${ID:-}" = ubuntu ] ); then
  export MOTD_SHOWN="${MOTD_SHOWN:-crowsl}"
fi
