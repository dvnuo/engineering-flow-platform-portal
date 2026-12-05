#!/usr/bin/env bash
# prepare-desktop-tools.sh - fill desktop-tools/ with the Windows programs the
# desktop app downloads from this Portal (docs/DESKTOP_CONTRACT.md, section 6).
#
#   scripts/prepare-desktop-tools.sh [--out DIR]
#
# Run it before building the Portal image: the Dockerfile copies desktop-tools/
# into the image, and a Portal that finds no tool there keeps its desktop side
# off. With --out it fills any other directory, one a running Portal reads
# included: every file is put in place whole, by a rename.
#
# The connectors' own tools are built from the engineering-flow-platform-tools
# repository: EFP_TOOLS_REPO_DIR, or a checkout next to this one, or a fresh
# clone. That needs Go.
#
# The other tools are not built here. Give one as a Windows file and the Portal
# offers it; leave it out and the Portal does not:
#
#   DESKTOP_KUBECTL_SOURCE      kubectl.exe
#   DESKTOP_AWS_CLI_SOURCE      the AWS CLI's folder (the one that holds aws.exe), or a zip of it
#   DESKTOP_ADFS_ASSUME_SOURCE  adfs-assume.exe, for aws-auth with the adfs-assume provider
#   DESKTOP_SAML2AWS_SOURCE     saml2aws.exe, for aws-auth with the saml2aws provider
#
# An .exe is offered as <tool>.exe. A folder or a .zip is offered as <tool>.zip
# and must hold <tool>.exe; that needs Python.
#
# The app itself is offered the same way, for members to get it and to update:
#
#   DESKTOP_APP_SOURCE          efp-desktop.exe, as its own build made it
#   DESKTOP_APP_RELEASE         the statement that build signed about it; by default
#                               efp-desktop.release.json next to the program
#
# The statement must describe the program, or the run stops. That needs Python.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUTPUT_DIR="$ROOT/desktop-tools"
TOOLS_REPO_URL="https://github.com/dvnuo/engineering-flow-platform-tools.git"
TARGET_GOOS="windows"
TARGET_GOARCH="amd64"

# Built from the tools repository, one cmd/<tool> each.
BUILT_TOOLS="jira confluence jenkins nexus splunk pgsql heet aws-auth"
# Staged from the *_SOURCE paths above.
PROVIDED_TOOLS="aws kubectl adfs-assume saml2aws"
# The two lists together are TOOL_SPECS in app/services/desktop/catalogue.py:
# tests/test_desktop_client.py compares them.

TEMP_DIR=""
STAGE=""
TOOLS_REPO_DIR=""
PYTHON=""

log() {
  printf '[prepare-desktop-tools] %s\n' "$*" >&2
}

die() {
  printf '[prepare-desktop-tools] ERROR: %s\n' "$*" >&2
  exit 1
}

cleanup() {
  if [[ -n "$TEMP_DIR" && -d "$TEMP_DIR" ]]; then
    rm -rf "$TEMP_DIR"
  fi
  if [[ -n "$STAGE" && -d "$STAGE" ]]; then
    rm -rf "$STAGE"
  fi
}
trap cleanup EXIT

usage() {
  echo "Usage: scripts/prepare-desktop-tools.sh [--out DIR]" >&2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --out)
      [[ $# -ge 2 && -n "$2" ]] || { usage; exit 2; }
      OUTPUT_DIR="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      usage
      exit 2
      ;;
  esac
done

is_absolute() {
  [[ "$1" == /* || "$1" =~ ^[A-Za-z]:[\\/] ]]
}

resolve_tools_repo_dir() {
  local candidate
  if [[ -n "${EFP_TOOLS_REPO_DIR:-}" ]]; then
    candidate="$EFP_TOOLS_REPO_DIR"
    is_absolute "$candidate" || candidate="$ROOT/$candidate"
    [[ -d "$candidate" ]] || die "EFP_TOOLS_REPO_DIR does not exist: $candidate"
    TOOLS_REPO_DIR="$candidate"
    return
  fi

  candidate="$(cd "$ROOT/.." && pwd)/engineering-flow-platform-tools"
  if [[ -d "$candidate" ]]; then
    TOOLS_REPO_DIR="$candidate"
    return
  fi

  command -v git >/dev/null 2>&1 || die "git is required to clone engineering-flow-platform-tools"
  TEMP_DIR="$(mktemp -d)"
  log "Cloning engineering-flow-platform-tools into a temporary directory"
  git clone --depth 1 "$TOOLS_REPO_URL" "$TEMP_DIR/engineering-flow-platform-tools"
  TOOLS_REPO_DIR="$TEMP_DIR/engineering-flow-platform-tools"
}

# A Windows program starts with "MZ". This catches the Linux binary of the
# same name that the runtime image is built with.
is_windows_program() {
  [[ "$(head -c 2 "$1" 2>/dev/null)" == "MZ" ]]
}

need_python() {
  if [[ -n "$PYTHON" ]]; then
    return
  fi
  if command -v python3 >/dev/null 2>&1; then
    PYTHON="python3"
  elif command -v python >/dev/null 2>&1; then
    PYTHON="python"
  else
    die "Python is required to pack or check a tool that is a folder or a zip"
  fi
}

# zip_holds <zip> <tool>: the archive holds <tool>.exe, in any folder of it.
zip_holds() {
  need_python
  "$PYTHON" - "$1" "$2" <<'PY'
import sys
import zipfile

wanted = sys.argv[2].lower() + ".exe"
try:
    names = zipfile.ZipFile(sys.argv[1]).namelist()
except (OSError, zipfile.BadZipFile):
    sys.exit(1)
sys.exit(0 if any(name.replace("\\", "/").lower().rsplit("/", 1)[-1] == wanted for name in names) else 1)
PY
}

# pack_folder <folder> <zip>: the same folder always packs to the same bytes,
# so an unchanged tool keeps its hash and no desktop app downloads it again.
pack_folder() {
  need_python
  "$PYTHON" - "$1" "$2" <<'PY'
import os
import sys
import zipfile

source, target = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
    for folder, folders, files in os.walk(source):
        folders.sort()
        for name in sorted(files):
            path = os.path.join(folder, name)
            entry = zipfile.ZipInfo(os.path.relpath(path, source).replace(os.sep, "/"), date_time=(1980, 1, 1, 0, 0, 0))
            entry.external_attr = 0o644 << 16
            with open(path, "rb") as handle:
                archive.writestr(entry, handle.read(), zipfile.ZIP_DEFLATED, 6)
PY
}

source_of() {
  case "$1" in
    aws) printf '%s' "${DESKTOP_AWS_CLI_SOURCE:-}" ;;
    kubectl) printf '%s' "${DESKTOP_KUBECTL_SOURCE:-}" ;;
    adfs-assume) printf '%s' "${DESKTOP_ADFS_ASSUME_SOURCE:-}" ;;
    saml2aws) printf '%s' "${DESKTOP_SAML2AWS_SOURCE:-}" ;;
    *) die "no source is defined for $1" ;;
  esac
}

stage_provided() {
  local name="$1" source
  source="$(source_of "$name")"
  if [[ -z "$source" ]]; then
    log "$name: no source given, so the Portal will not offer it"
    return
  fi
  is_absolute "$source" || source="$ROOT/$source"

  if [[ -d "$source" ]]; then
    [[ -n "$(find "$source" -type f -iname "$name.exe" -print -quit)" ]] || die "$name: the folder holds no $name.exe: $source"
    pack_folder "$source" "$STAGE/$name.zip"
    log "$name: packed the folder $source"
    return
  fi
  [[ -f "$source" ]] || die "$name: the source does not exist: $source"
  case "$source" in
    *.zip|*.ZIP)
      zip_holds "$source" "$name" || die "$name: not a zip that holds $name.exe: $source"
      cp "$source" "$STAGE/$name.zip"
      ;;
    *)
      is_windows_program "$source" || die "$name: not a Windows program: $source"
      cp "$source" "$STAGE/$name.exe"
      ;;
  esac
  log "$name: staged from $source"
}

# The app itself, with the statement its build signed. The Portal offers the
# two together or not at all, so one that does not fit the other stops the run.
stage_app() {
  local source="${DESKTOP_APP_SOURCE:-}" statement="${DESKTOP_APP_RELEASE:-}"
  if [[ -z "$source" ]]; then
    log "efp-desktop: no source given, so the Portal will not offer the app itself"
    return
  fi
  is_absolute "$source" || source="$ROOT/$source"
  [[ -f "$source" ]] || die "efp-desktop: the source does not exist: $source"
  is_windows_program "$source" || die "efp-desktop: not a Windows program: $source"
  if [[ -z "$statement" ]]; then
    statement="$(dirname "$source")/efp-desktop.release.json"
  fi
  is_absolute "$statement" || statement="$ROOT/$statement"
  [[ -f "$statement" ]] || die "efp-desktop: the build's release statement is missing: $statement"
  need_python
  "$PYTHON" - "$source" "$statement" <<'PY' || die "efp-desktop: the release statement does not describe this program: $statement"
import base64
import hashlib
import json
import os
import re
import sys

program, statement = sys.argv[1], sys.argv[2]
try:
    with open(statement, encoding="utf-8") as handle:
        said = json.load(handle)
    digest = hashlib.sha256()
    with open(program, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    fits = (
        isinstance(said, dict)
        and re.fullmatch(r"\d{1,6}(\.\d{1,6}){1,3}", str(said.get("version", ""))) is not None
        and said.get("sha256") == digest.hexdigest()
        and said.get("size") == os.path.getsize(program)
        and len(base64.b64decode(str(said.get("signature", "")), validate=True)) == 64
    )
except (OSError, ValueError):
    fits = False
sys.exit(0 if fits else 1)
PY
  cp "$source" "$STAGE/efp-desktop.exe"
  cp "$statement" "$STAGE/efp-desktop.release.json"
  log "efp-desktop: staged from $source"
}

command -v go >/dev/null 2>&1 || die "go is required to build the tools"

resolve_tools_repo_dir
[[ -f "$TOOLS_REPO_DIR/go.mod" ]] || die "the tools repository has no go.mod: $TOOLS_REPO_DIR"
log "Using the tools repository: $TOOLS_REPO_DIR"

mkdir -p "$OUTPUT_DIR"
OUTPUT_DIR="$(cd "$OUTPUT_DIR" && pwd)"
# Inside the output directory, so that putting a file in place is a rename.
STAGE="$OUTPUT_DIR/.staging.$$"
rm -rf "$STAGE"
mkdir "$STAGE"

# The given files first: a wrong one stops the run before the builds, not after.
for tool_name in $PROVIDED_TOOLS; do
  stage_provided "$tool_name"
done
stage_app

for tool_name in $BUILT_TOOLS; do
  [[ -f "$TOOLS_REPO_DIR/cmd/$tool_name/main.go" ]] || die "the tools repository has no cmd/$tool_name"
  log "Building $tool_name.exe ($TARGET_GOOS/$TARGET_GOARCH)"
  (
    cd "$TOOLS_REPO_DIR"
    # No build paths and no commit in the program: one that did not change
    # keeps its hash from build to build, and no desktop app downloads it again.
    CGO_ENABLED=0 GOOS="$TARGET_GOOS" GOARCH="$TARGET_GOARCH" \
      go build -trimpath -buildvcs=false -o "$STAGE/$tool_name.exe" "./cmd/$tool_name"
  )
  is_windows_program "$STAGE/$tool_name.exe" || die "the build of $tool_name is not a Windows program"
done

published=()
for staged in "$STAGE"/*; do
  [[ -f "$staged" ]] || continue
  file_name="$(basename "$staged")"
  chmod 0644 "$staged"
  if [[ -f "$OUTPUT_DIR/$file_name" ]] && cmp -s "$staged" "$OUTPUT_DIR/$file_name"; then
    rm -f "$staged"
  else
    mv -f "$staged" "$OUTPUT_DIR/$file_name"
  fi
  published+=("$file_name")
done

# What an earlier run left and this one did not make: a tool that is no longer
# built, or one whose source is no longer given.
for existing in "$OUTPUT_DIR"/*.exe "$OUTPUT_DIR"/*.zip "$OUTPUT_DIR"/*.json; do
  [[ -f "$existing" ]] || continue
  file_name="$(basename "$existing")"
  keep=""
  for name in "${published[@]}"; do
    if [[ "$name" == "$file_name" ]]; then
      keep="yes"
      break
    fi
  done
  if [[ -z "$keep" ]]; then
    rm -f "$existing"
    log "Removed $file_name, which this run did not make"
  fi
done

for file_name in "${published[@]}"; do
  if command -v sha256sum >/dev/null 2>&1; then
    digest="$(sha256sum "$OUTPUT_DIR/$file_name" | cut -d ' ' -f 1)"
  else
    digest="-"
  fi
  log "$(printf '%-18s %10s bytes  %s' "$file_name" "$(wc -c < "$OUTPUT_DIR/$file_name" | tr -d ' ')" "$digest")"
done
log "Prepared ${#published[@]} files in $OUTPUT_DIR"
