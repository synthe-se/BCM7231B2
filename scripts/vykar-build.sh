#!/bin/bash
# In-container build of vykar-server (the backup role's append-only repository server) from the
# release's sources, invoked by the Makefile: VYKAR_VERSION, VYKAR_SHA256 (the source tarball's).
# Without mimalloc, vykar's allocator on musl: it does not link for MIPS32 R1 (__popcountsi2), and
# two threads have no use for it.
set -euo pipefail
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
T="vykar-${VYKAR_VERSION:?}.tar.gz"
fetch "$T" "https://github.com/borgbase/vykar/archive/refs/tags/$VYKAR_VERSION.tar.gz"
echo "${VYKAR_SHA256:?}  /dl/$T" | sha256sum -c - || { rm -f "/dl/$T"; exit 1; }
rm -rf /tmp/vykar && mkdir /tmp/vykar && tar xzf "/dl/$T" -C /tmp/vykar --strip-components=1
for f in Cargo.toml src/main.rs; do
    sed -i 's/cfg(target_env = "musl")/cfg(all(target_env = "musl", not(target_arch = "mips")))/' "/tmp/vykar/crates/vykar-server/$f"
    grep -q 'not(target_arch = "mips")' "/tmp/vykar/crates/vykar-server/$f" || { echo "!! $f: mimalloc's cfg moved"; exit 1; }
done
exec bash "$(dirname "$0")/rust-build.sh" /tmp/vykar vykar-server -p vykar-server
