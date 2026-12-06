#!/usr/bin/env bash
# Generate disposable offline instances using the normal instance/Quadlet writer.
# Called only by diagnostics/deep.py, in a separate process with private config.
deep_prepare() {
  local name=$1 image=$2 variant=$3 workspace=$4 port=$5 private=$6
  [[ "$name" =~ ^deep-[a-f0-9]{32}-(pi|pi-web|paperclip)$ ]] || fail 'Invalid deep-check name'
  STATE_DIR=$private
  INSTANCE_DIR=$private/containers
  INSTANCE_NAME=$name
  INSTANCE_IMAGE=$image
  INSTANCE_VARIANT=$variant
  INSTANCE_WORKSPACE=$workspace
  INSTANCE_NETWORK=offline
  INSTANCE_POLICY_VERSION=2
  INSTANCE_UI_PORT=$port
  INSTANCE_PORTS=''
  INSTANCE_VOLUMES=''
  save_instance || return
  write_quadlet "$name"
}
