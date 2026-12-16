#!/bin/sh
# Check BUILD_INFO.json inside a built backend image (ADR 0001 revision 8, T-BUILD):
# present, owned by root, mode 0444, not writable by the runtime user (uid 10001), holding
# the expected SHA, dirty flag and source, ignoring look-alike environment variables, and
# verified against the image's own lockfile and installed packages.
# Usage: deploy/verify-image.sh IMAGE EXPECTED_SHA EXPECTED_DIRTY(true|false) EXPECTED_SOURCE
set -eu
image=$1
docker run --rm -i --user 10001 \
    -e WI_GIT_SHA=ffffffffffffffffffffffffffffffffffffffff \
    -e WI_GIT_DIRTY=true -e WI_BUILD_SOURCE=local \
    -e EXPECTED_SHA="$2" -e EXPECTED_DIRTY="$3" -e EXPECTED_SOURCE="$4" \
    "$image" python - <<'PY'
import os
import stat
from weekly_intel.provenance import BUILD_INFO_PATH, CONTAINER_LOCKFILE, read_build_info, verify_runtime

st = BUILD_INFO_PATH.stat()
assert st.st_uid == 0, f"owner uid {st.st_uid}, expected 0"
assert stat.S_IMODE(st.st_mode) == 0o444, oct(stat.S_IMODE(st.st_mode))
assert not os.access(BUILD_INFO_PATH, os.W_OK), "runtime user can write BUILD_INFO.json"
try:
    BUILD_INFO_PATH.open("a").close()
except PermissionError:
    pass
else:
    raise AssertionError("runtime user opened BUILD_INFO.json for writing")
info = read_build_info()
assert info.git_sha == os.environ["EXPECTED_SHA"], info
assert info.git_dirty == (os.environ["EXPECTED_DIRTY"] == "true"), info
assert info.build_source == os.environ["EXPECTED_SOURCE"], info
result = verify_runtime(info, lockfile=CONTAINER_LOCKFILE, db_server_version="not-connected")
assert result.environment_verified, "lockfile or installed packages do not match the build"
print("BUILD_INFO.json ok:", info)
PY
