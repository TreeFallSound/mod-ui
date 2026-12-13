#!/usr/bin/env bash
# Deploy mod-ui source to the running device via rsync and restart the service.
# Override PISTOMP_HOST / PISTOMP_USER if your device differs from the default.
#
# Usage:
#   ./deploy.sh                 # sync Python + HTML, restart service
#   ./deploy.sh --build-utils   # build libmod_utils.so on the device first (needed when utils/ changed)
set -euo pipefail

HOST="${PISTOMP_HOST:-pistomp.local}"
USER="${PISTOMP_USER:-pistomp}"
TARGET="${USER}@${HOST}"

VENV="/opt/pistomp/venvs/mod-ui"
HTML_DIR="/opt/pistomp/mod-ui/html"

PYTHON_VERSION="$(ssh "${TARGET}" "ls ${VENV}/lib/" | grep -oE 'python[0-9]+\.[0-9]+' | head -1 | grep -oE '[0-9]+\.[0-9]+')"
SITE_PACKAGES="${VENV}/lib/python${PYTHON_VERSION}/site-packages"

echo "==> Deploying to ${TARGET} (Python ${PYTHON_VERSION})"

BUILD_UTILS=0
if [[ "${1:-}" == "--build-utils" ]]; then
    BUILD_UTILS=1
    # modtools/utils.py carries the ctypes layout of the structs in libmod_utils.so.
    # The library is built now but installed at the very end (see below), so a failure
    # in any of the syncs leaves the old library and the old bindings together.
    echo "==> Building utils on device"
    # Wipe the directory first: rsync --delete never removes *.o (they are excluded),
    # so a stale object from a previous build would be linked into the new library.
    ssh "${TARGET}" "rm -rf /tmp/mod-ui-utils"
    rsync -az --exclude='*.o' --exclude='*.so' \
        utils/ "${TARGET}:/tmp/mod-ui-utils/"
    ssh "${TARGET}" "make -C /tmp/mod-ui-utils"
else
    # The layout in utils/ must be the one the installed library was built from.
    # rsync -c compares checksums; anything it would transfer means the library was
    # built from different source.
    DIFFERS="$(rsync -rcn --itemize-changes --exclude='*.o' --exclude='*.so' \
        utils/ "${TARGET}:${SITE_PACKAGES}/modtools/utils-src/" | grep -v '^\.d' || true)"
    if [[ -n "${DIFFERS}" ]]; then
        echo "!! utils/ differs from the build installed on the device:" >&2
        echo "${DIFFERS}" >&2
        echo "   The installed libmod_utils.so may not match modtools/utils.py." >&2
        echo "   Run ./deploy.sh --build-utils once; plain ./deploy.sh works again after it." >&2
        exit 1
    fi
fi

rsync -az --delete --exclude='__pycache__' --exclude='*.pyc' \
    mod/ "${TARGET}:${SITE_PACKAGES}/mod/"

# Exclude libmod_utils.so: it is ARM64 and must be built on the device (see --build-utils).
rsync -az --delete --exclude='__pycache__' --exclude='*.pyc' --exclude='libmod_utils.so' \
    --exclude='utils-src/' \
    modtools/ "${TARGET}:${SITE_PACKAGES}/modtools/"

rsync -az --delete \
    html/ "${TARGET}:${HTML_DIR}/"

# Last, so a failure above cannot leave new bindings (already synced) with an old library.
if [[ "${BUILD_UTILS}" == "1" ]]; then
    echo "==> Installing libmod_utils.so"
    ssh "${TARGET}" "cp /tmp/mod-ui-utils/libmod_utils.so ${SITE_PACKAGES}/modtools/"
    # The source the installed library was built from, kept next to it (not in /tmp).
    rsync -az --delete --exclude='*.o' --exclude='*.so' \
        utils/ "${TARGET}:${SITE_PACKAGES}/modtools/utils-src/"
fi

echo "==> Restarting mod-ui"
ssh "${TARGET}" "sudo systemctl restart mod-ui"

echo "==> Done"
