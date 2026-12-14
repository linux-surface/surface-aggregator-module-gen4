#!/usr/bin/env python3
"""Surface Book 1 clipboard-detach support (userspace workaround).

The SB1 latch is driven by the base EC via the SAM (MSHW0030,
HID-over-I2C 045E:0914). Holding the detach button makes SAM emit a
vendor HID input report 0x24 code 0x02 to the host, after which SAM
waits for the host to prepare the detach and answer. On Windows the
Surface driver stack does that; on Linux nothing does, so the EC
lights its LED, times out, and the latch never releases.

Two host actions make the latch open (validated on a Surface Book,
i7-6600U, UEFI 92.3748.768, linux-surface 7.3.6):

  1. Register the attached base with the firmware by calling the
     VGBI _DSM (sysfs dgpu_dsmcall=1 on MSHW0041), followed by
     dgpu_power=0 (HGOF). Windows does this at boot/attach; Linux
     never does, leaving the firmware ATCH flag at 0. This daemon
     runs it at start, on every (re)attach, and after re-opening
     the SAM device (e.g. after suspend/resume).

  2. Answer a 0x24/0x02 detach event while the base is attached by
     powering the dGPU down (HGOF, which also sends SAM command 4)
     and sending SAM command 7 ("apps not present") as a feature
     report (and output report) 0x24 on the SAM HID device. The
     latch then releases while the button is still held.

If the dGPU is present and appears to be in use, step 2 is refused
(the latch stays locked) instead of powering a busy GPU off; close
the application using it and press the button again. That path was
not exercised on real hardware during development (dGPU was off),
so treat it as a safety net, not a tested sequence.

Runs as root (needs /dev/hidraw* for the SAM and the MSHW0041 sysfs
attributes). Logs to stdout, e.g. under the accompanying systemd
unit: journalctl -u sb1-detach.
"""
import ctypes
import fcntl
import glob
import os
import shutil
import signal
import subprocess
import threading
import time

DGPU_POWER = "/sys/bus/platform/devices/MSHW0041:00/dgpu_power"
DGPU_DSMCALL = "/sys/bus/platform/devices/MSHW0041:00/dgpu_dsmcall"
BAT2_PRESENT = "/sys/class/power_supply/BAT2/present"
GPU_PCI = "/sys/bus/pci/devices/0000:01:00.0"


def log(msg):
    print(f"sb1-detach: {time.strftime('%H:%M:%S')} {msg}", flush=True)


def set_feature(fd, report):
    req = ((3 << 30) | (ord('H') << 8) | (0x06 << 0) | (len(report) << 16))
    buf = (ctypes.c_char * len(report)).from_buffer(bytearray(report))
    fcntl.ioctl(fd, req, buf, True)


def send_code(fd, code):
    data = bytes([0x24, code & 0xFF, 0x00] + [0] * 14)
    try:
        set_feature(fd, data)
        log(f"sent feature report 0x24 code={code}")
    except Exception as e:
        log(f"feature report code={code} failed: {e}")
    try:
        os.write(fd, data)
        log(f"sent output report 0x24 code={code}")
    except Exception as e:
        log(f"output report code={code} failed: {e}")


def write_sysfs(path, value):
    with open(path, "w") as f:
        f.write(value)


def base_attached():
    try:
        return open(BAT2_PRESENT).read().strip() == "1"
    except Exception:
        return False


def dgpu_in_use():
    """True if an NVIDIA dGPU is present and processes hold it open."""
    if not os.path.isdir(GPU_PCI):
        return False
    fuser = shutil.which("fuser")
    if fuser is None:
        return False
    try:
        out = subprocess.run([fuser, "/dev/nvidia*"],
                             capture_output=True, text=True, timeout=5)
        return bool(out.stdout.strip() or out.stderr.strip())
    except Exception:
        return False


def power_down_dgpu():
    """Power the dGPU off if present and idle. Returns True to proceed."""
    if dgpu_in_use():
        log("dGPU appears to be in use; refusing to power it off. "
            "Close applications using it, then try detaching again.")
        return False
    if os.path.isdir(GPU_PCI):
        try:
            write_sysfs(os.path.join(GPU_PCI, "remove"), "1")
        except Exception as e:
            log(f"PCI remove of dGPU failed (continuing): {e}")
    try:
        write_sysfs(DGPU_POWER, "0")
    except Exception as e:
        log(f"dgpu_power=0 (HGOF) failed: {e}")
        return False
    return True


def precondition(why):
    if not base_attached():
        log(f"precondition ({why}) skipped: base not attached")
        return
    try:
        write_sysfs(DGPU_DSMCALL, "1")
        log(f"precondition ({why}): dgpu_dsmcall=1 OK")
    except Exception as e:
        log(f"precondition ({why}): dgpu_dsmcall failed: {e}")
    time.sleep(1.0)
    if power_down_dgpu():
        log(f"precondition ({why}): dgpu_power=0 (HGOF) OK")


def find_sam_hidraw():
    for dev in sorted(glob.glob("/sys/bus/hid/devices/0018:045E:0914.*")):
        for d in sorted(glob.glob(os.path.join(dev, "hidraw", "hidraw*"))):
            try:
                minor = open(os.path.join(d, "dev")).read().strip().split(":")[1]
                path = f"/dev/hidraw{minor}"
                if os.path.exists(path):
                    return path
            except Exception:
                continue
    return None


stop = threading.Event()


def attach_watcher():
    attached = base_attached()
    log(f"attach watcher start: attached={attached}")
    while not stop.is_set():
        now = base_attached()
        if now != attached:
            attached = now
            if attached:
                log("base attached")
                time.sleep(1.0)  # let USB/BAT2 settle
                precondition("attach")
            else:
                log("base detached (screen off base or latch open)")
        stop.wait(2.0)


def main():
    def _term(signum, frame):
        stop.set()
    signal.signal(signal.SIGTERM, _term)
    signal.signal(signal.SIGINT, _term)

    log(f"starting pid={os.getpid()}")
    precondition("start")
    threading.Thread(target=attach_watcher, daemon=True).start()

    last_trigger = 0.0
    opened_before = False
    while not stop.is_set():
        path = find_sam_hidraw()
        if path is None:
            log("SAM hidraw device not found, retrying in 2s")
            stop.wait(2.0)
            continue
        try:
            fd = os.open(path, os.O_RDWR)
        except Exception as e:
            log(f"open {path} failed: {e}")
            stop.wait(2.0)
            continue
        if opened_before:
            # Device was re-opened (e.g. after suspend/resume); the
            # firmware attach registration may not survive that.
            precondition("reopen")
        opened_before = True
        log(f"listening on {path}")
        try:
            while not stop.is_set():
                data = os.read(fd, 256)  # blocking: no polling
                if not data:
                    continue
                log(f"SAM report len={len(data)} hex={data.hex(' ')}")
                if len(data) >= 2 and data[0] == 0x24 and data[1] == 0x02:
                    now = time.time()
                    if now - last_trigger <= 3.0:
                        continue
                    last_trigger = now
                    if not base_attached():
                        log("detach event while base detached: ignoring")
                        continue
                    log("detach-button event: answering (HGOF + SCMD 7)")
                    if not power_down_dgpu():
                        continue
                    time.sleep(0.3)
                    send_code(fd, 7)
        except Exception as e:
            log(f"SAM read error: {e}; reopening")
        finally:
            try:
                os.close(fd)
            except Exception:
                pass
            stop.wait(1.0)
    log("stopping")


if __name__ == "__main__":
    main()
