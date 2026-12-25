#!/bin/sh
# Root helper for ASR Assist "reboot the node". It can do exactly one thing:
# schedule a normal system reboot a few seconds from now, so the web reply can
# be sent first. It takes no other input. In a container it only restarts that container, and only where a marker file allows it.
set -eu

[ "$#" -eq 1 ] || { echo "Usage: allscan-reimagined-reboot --now|--self-test" >&2; exit 2; }

case "$1" in
  --self-test)
    if { [ -e /.dockerenv ] || grep -qaE 'docker|containerd|lxc' /proc/1/cgroup 2>/dev/null; } && [ -e /etc/allscan-reimagined/container-restart-ok ]; then
      echo "reboot helper self-test: ok (container restart mode)"; exit 0
    fi
    [ -x /bin/systemctl ] || [ -x /usr/bin/systemctl ] || { echo "systemctl is missing." >&2; exit 1; }
    echo "reboot helper self-test: ok"
    ;;
  --now)
    if [ -e /.dockerenv ] || grep -qaE 'docker|containerd|lxc' /proc/1/cgroup 2>/dev/null; then
      # In a container the only safe "reboot" is to restart this container: stop PID 1 and let Docker's restart policy bring it back.
      # That is only allowed where the installer left the marker file (it is written only when the restart policy is on).
      if [ -e /etc/allscan-reimagined/container-restart-ok ]; then
        /usr/bin/logger -t allscan-reimagined "ASR Assist: container restart requested; restarting in 5 seconds" 2>/dev/null || true
        nohup sh -c 'sleep 5; kill -TERM 1' >/dev/null 2>&1 &
        exit 5
      fi
      echo "This node runs in a container; reboot the host instead." >&2
      exit 3
    fi
    systemctl_bin=/bin/systemctl
    [ -x "$systemctl_bin" ] || systemctl_bin=/usr/bin/systemctl
    run_bin=/usr/bin/systemd-run
    [ -x "$run_bin" ] || run_bin=/bin/systemd-run
    [ -x "$run_bin" ] || { echo "systemd-run is missing." >&2; exit 1; }
    if "$systemctl_bin" is-active --quiet allscan-reimagined-assist-reboot.timer 2>/dev/null; then
      echo "A reboot is already scheduled." >&2
      exit 4
    fi
    /usr/bin/logger -t allscan-reimagined "ASR Assist: reboot requested; rebooting in 5 seconds" 2>/dev/null || true
    exec "$run_bin" --quiet --no-block --on-active=5 --unit=allscan-reimagined-assist-reboot "$systemctl_bin" reboot
    ;;
  *) echo "Invalid command." >&2; exit 2 ;;
esac
