#!/bin/zsh
set -euo pipefail

usage() {
  cat <<'EOF'
stage_gemc_ci_artifacts_to_work.zsh - Stage AlmaLinux GEMC deploy tarballs on jlabl2.

Stages complete installations into <workdir>/stage/<distro>/clas12Tags/<gt>.
Artifacts come from ghcr.io/gemc/clas12tags:<gt>-almalinux-<version>-amd64 builds.

Options:
  -w, --workdir DIR     Working directory (default: /work/clas12/ungaro/tmp)
  -d, --distros LIST    Comma-separated almalinux-9.4,almalinux-10 (default: both)
      --gt TAG          GEMC tag (default: dev)
      --dry-run         Print actions without downloads or filesystem changes
  -h, --help            Show this help

Requires python3 with requests, curl, tar, and bash. Downloads Geant4 datasets on jlabl2.
EOF
}

dry_run=0
workdir=/work/clas12/ungaro/tmp
distros_csv=almalinux-9.4,almalinux-10
gt=dev
artifact_py="${0:A:h}/bin/get_last_ci_artifact.py"

while (( $# )); do
  case "$1" in
    --dry-run) dry_run=1; shift ;;
    -w|--workdir) workdir="${2:?missing value for $1}"; shift 2 ;;
    -d|--distros) distros_csv="${2:?missing value for $1}"; shift 2 ;;
    --gt) gt="${2:?missing value for $1}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) print -u2 -- "Unknown option: $1"; usage; exit 2 ;;
  esac
done

die() { print -u2 -- "ERROR: $*"; exit 1; }
run() {
  if (( dry_run )); then
    print -r -- "[dry-run] ${(q)@}"
  else
    "$@"
  fi
}

distros=("${(@s:,:)distros_csv}")
[[ -n "$distros_csv" ]] || die "No distros selected."
[[ -n "$gt" && "$gt" != */* && "$gt" != . && "$gt" != .. ]] || die "Invalid GEMC tag: $gt"
for d in "${distros[@]}"; do
  [[ "$d" == almalinux-9.4 || "$d" == almalinux-10 ]] || die "Unsupported distro: $d"
done

# The farm firewall permits artifact and dataset downloads only from jlabl2.
if (( ! dry_run )); then
  [[ "$(hostname -s)" == jlabl2 ]] || die "Artifact staging must run on jlabl2."
fi
[[ -f "$artifact_py" ]] || die "Artifact script not found: $artifact_py"

stage_base="${workdir:A}/stage"
for d in "${distros[@]}"; do
  final="${stage_base}/${d}"
  tmp="${stage_base}/${d}.new"
  install_dir="${tmp}/clas12Tags/${gt}"
  echo "Staging ${gt}-${d}-amd64 -> $final"
  run rm -rf -- "$tmp"
  run mkdir -p -- "$install_dir"
  run python3 "$artifact_py" almalinux --os-version "${d#almalinux-}" --arch amd64 \
    --tag "$gt" --output "$install_dir"

  # Physics datasets are excluded from the tarball and must be staged before CVMFS sync.
  if (( ! dry_run )); then
    [[ -x "$install_dir/bin/gemc" && -d "$install_dir/experiments" &&
       -f "$install_dir/clas12tags.env" && -f "$install_dir/install_geant4_data.sh" ]] ||
      die "Incomplete install tarball for $d"
    if [[ -d "$final/clas12Tags/$gt/geant4-data" ]]; then
      run cp -a -- "$final/clas12Tags/$gt/geant4-data" "$install_dir/"
    fi
  fi
  run bash "$install_dir/install_geant4_data.sh"
  run bash -c 'CLAS12TAGS_HOME="$1"; source "$1/clas12tags.env"' _ "$install_dir"

  # Publish only after both the installation and its datasets are ready.
  run rm -rf -- "$final"
  run mv -- "$tmp" "$final"
done

echo "Done staging."
