#!/usr/bin/env bash
# Run a command inside a throwaway X11 desktop for CI: Xvfb plus the AT-SPI bus,
# under the dbus-run-session the workflow starts. The engine receives DISPLAY,
# DBUS_SESSION_BUS_ADDRESS and the other Linux display variables the way ZLO
# passes them (see ENGINE_PACKAGE.md).
set -euo pipefail
export DISPLAY=:99 XDG_SESSION_TYPE=x11
# The engine runs its AT-SPI runtime with `python3` from PATH, which must be the
# system Python (it has python3-gi), not the one actions/setup-python installs.
export PATH="/usr/bin:/bin:$PATH"
if ! xdpyinfo >/dev/null 2>&1; then
  Xvfb :99 -screen 0 1600x1000x24 -nolisten tcp >/tmp/xvfb.log 2>&1 &
  for _ in $(seq 50); do xdpyinfo >/dev/null 2>&1 && break; sleep 0.1; done
fi
/usr/libexec/at-spi-bus-launcher --launch-immediately >/tmp/atspi.log 2>&1 &
sleep 1
exec "$@"
