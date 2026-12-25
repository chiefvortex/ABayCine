#!/usr/bin/env python3
"""
jiritsu_lib.py - Sony USB service access: MSC auth -> 0x0336 -> service auth -> Jiritsu commands.
"""
import os
import struct
import sys
import time

# ----  Sony-PMCA-RE (ma1co, MIT) ----
# $PMCA_ROOT > ../ref_a7c2_fl23/a7c2_fl23_preview > ../vendor
#  vendor 
#   export PMCA_ROOT=/path/to/a7c2-fl23-research/a7c2_fl23_preview
_HERE = os.path.dirname(os.path.abspath(__file__))
_CANDS = [
    os.environ.get('PMCA_ROOT'),
    os.path.join(_HERE, '..', 'ref_a7c2_fl23', 'a7c2_fl23_preview'),
    os.path.join(_HERE, 'vendor'),
]
for _p in _CANDS:
    if not _p:
        continue
    _sub = None
    if os.path.isdir(os.path.join(_p, 'pmca')):
        _sub = _p
    elif os.path.isdir(os.path.join(_p, 'vendor', 'pmca')):
        _sub = os.path.join(_p, 'vendor')
    if _sub:
        sys.path.insert(0, _sub)
        sys.path.insert(0, _p)
        break
else:
    sys.exit(' Sony-PMCA-RE clone ma1co/Sony-PMCA-RE \n'
             '  QAQLeonard/a7c2-fl23-research vendor/pmca\n'
             '   export PMCA_ROOT=< pmca/ >')

import usb.core
import usb.util
import usb.backend.libusb1
import libusb_package

from pmca.usb.driver.generic import GenericUsbDriver
from pmca.usb.driver.generic.libusb import UsbBackend
from pmca.usb.sony import SonySenserAuthDevice, SonySenserDevice

MSC_PID = 0x0D29
SVC_PID = 0x0336


def libusb_backend():
    return usb.backend.libusb1.get_backend(find_library=libusb_package.find_library)


def find(pid):
    devs = list(usb.core.find(find_all=True, idVendor=0x054c, idProduct=pid,
                              backend=libusb_backend()))
    return devs[0] if devs else None


def wait_for(pid, timeout):
    t0 = time.time()
    while time.time() - t0 < timeout:
        d = find(pid)
        if d is not None:
            return d
        time.sleep(0.5)
    return None


def present():
    """PIDs of the camera modes (MSC, service) currently on the bus."""
    return [pid for pid in (MSC_PID, SVC_PID) if find(pid) is not None]


def reset_devices(settle=2.5, verbose=False):
    """USB-reset any 0x0336 / 0x0D29 device to clear stale claims and stalls. Returns the PIDs hit."""
    hit = []
    for pid in (SVC_PID, MSC_PID):
        d = find(pid)
        if d is None:
            continue
        hit.append(pid)
        try:
            d.reset()
        except Exception as e:
            if verbose:
                print(f'  reset 0x{pid:04x} failed: {type(e).__name__}: {e}')
        try:
            usb.util.dispose_resources(d)
        except Exception:
            pass
    if hit:
        time.sleep(settle)
    return hit


class Jiritsu:
    """Jiritsu command channel over an authenticated Senser session."""

    def __init__(self, auth, ch):
        self.auth = auth
        self.ch = ch

    def pkt(self, pfunc, data, retries=2, delay=0.6):
        """Send a packet, retrying USB errors. Use retries=0 for non-idempotent FORMAT/FIRMUP."""
        last = None
        for i in range(retries + 1):
            try:
                return self.ch.sendSenserPacket(pfunc, data)
            except Exception as e:
                last = e
                if i < retries:
                    time.sleep(delay * (i + 1))
        raise last

    def jiritsu(self, cmd, data=b'', retries=2):
        resp, out = self.pkt(0x40, struct.pack('<HH', 0x1001, cmd) + data,
                             retries=retries)
        if resp:
            return ('resp', resp), b''
        if len(out) < 4:
            return ('short', len(out)), out
        return struct.unpack_from('<I', out)[0], out[4:]

    # ---- Jiritsu file access (/tmp/jiritsu only) ----
    def select(self, path):
        return self.jiritsu(15, b'\0' + path.encode() + b'\0')

    def read_file(self, path):
        self.select(path)
        return self.jiritsu(17, b'\0\xff\0')

    def write_file(self, path, data):
        self.select(path)
        return self.jiritsu(16, b'\0\xff\0' + data)

    def delete_file(self, path):
        self.select(path)
        return self.jiritsu(18, b'\0\xff')

    # ---- FileControl (pFunc 0xff01) ----
    def file_read(self, filename):
        fn = filename.encode('latin1')
        fn += b'\0' * (4 - len(fn) % 4)
        hdr = struct.pack('<HH', 2, len(fn))     # cmd=READ, filenameSize
        return self.pkt(0xff01, hdr + fn)

    def file_write(self, filename, data):
        fn = filename.encode('latin1')
        fn += b'\0' * (4 - len(fn) % 4)
        hdr = struct.pack('<HH', 1, len(fn))     # cmd=WRITE
        return self.pkt(0xff01, hdr + fn + data)

    def stop(self):
        try:
            self.auth.stop()
        except Exception:
            pass


def connect(timeout=90):
    """Switch the camera to service mode if needed and authenticate. None if it does not appear."""
    usb_to = int(os.environ.get('CAM_USB_TIMEOUT', '15000'))
    dev = find(SVC_PID)
    if dev is None:
        msc = find(MSC_PID)
        if msc is None:
            return None
        msc.default_timeout = usb_to
        auth = SonySenserAuthDevice(GenericUsbDriver(UsbBackend(msc)))
        auth.start()
        auth.authenticate()
        try:
            usb.util.dispose_resources(msc)
        except Exception:
            pass
        dev = wait_for(SVC_PID, timeout)
        if dev is None:
            return None

    dev.default_timeout = usb_to
    auth = SonySenserAuthDevice(GenericUsbDriver(UsbBackend(dev)))
    auth.start()
    auth.authenticate()
    return Jiritsu(auth, SonySenserDevice(auth.driver))


def health(j):
    """True if the session answers a Jiritsu or file read (FW 2.02 and 2.03 differ in which work)."""
    try:
        st, _ = j.jiritsu(0x400d)
        if isinstance(st, int) and st in (0, 0x10000006):
            return True
        st, _ = j.read_file('/tmp/jiritsu/tmmc.jit')
        if isinstance(st, int) and st == 0:
            return True
        resp, d = j.file_read('/version.txt')
        return resp == 1 and len(d) > 0
    except Exception:
        return False


LAST_ERROR = ''


# Camera USB mode by PID
MODE_HINT = {
    0x0D29: 'Mass Storage',
    0x0D96: 'MTP/PTP',
    0x0336: 'Senser service',
    0x0994: 'HID',
}


def scan_sony():
    """PIDs of every Sony (054C) USB device."""
    devs = list(usb.core.find(find_all=True, idVendor=0x054c,
                              backend=libusb_backend()))
    return [d.idProduct for d in devs]


def mode_hint(pids=None):
    """Describe the given (default: connected) Sony PIDs."""
    pids = scan_sony() if pids is None else pids
    return ', '.join(f'0x{p:04X} = {MODE_HINT.get(p, "unknown")}' for p in pids)


def probe_usb_state(pid=None):
    """Check whether the USB device can be opened, without claiming it.

    ok        : answers a descriptor request
    hung      : present but claimed elsewhere or stalled; needs a USB reset or replug
    no_driver : libusb cannot open it; on Windows bind libusbK/WinUSB with Zadig (not USBSTOR)
    absent    : not on the bus
    """
    pid = pid or (SVC_PID if find(SVC_PID) is not None else MSC_PID)
    d = find(pid)
    if d is None:
        return 'absent'
    try:
        r = d.ctrl_transfer(0x80, 0x06, 0x0100, 0, 18, 2000)
        return 'ok' if len(r) >= 18 else 'hung'
    except NotImplementedError:
        # pyusb raises this for LIBUSB_ERROR_NOT_SUPPORTED (-12): Windows still binds USBSTOR
        return 'no_driver'
    except usb.core.USBError as e:
        # Windows: 13 = EACCES, -12 = NOT_SUPPORTED
        if getattr(e, 'errno', None) in (13, -12):
            return 'no_driver'
        return 'hung'
    except Exception:
        return 'hung'


def connect_hardened(attempts=4, timeout=60):
    """Connect with health check, USB reset and retries. None on failure, reason in LAST_ERROR."""
    global LAST_ERROR
    soft_done = False
    svc_attempted = False
    for i in range(1, attempts + 1):
        pids = present()
        if not pids:
            others = [p for p in scan_sony() if p not in (MSC_PID, SVC_PID)]
            if others:
                if svc_attempted and 0x0994 in others:
                    LAST_ERROR = (
                        'The camera left service mode 0x0336 for HID 0x0994. On Windows, use Zadig to '
                        'give 054C:0336 the libusbK driver (not only 054C:0D29), then replug USB.'
                    )
                else:
                    LAST_ERROR = f'The camera is in another USB mode: {mode_hint(others)}'
                return None
            if wait_for(MSC_PID, 15) is None:
                LAST_ERROR = 'No camera found (0x0D29 / 0x0336)'
                continue
            pids = present()

        target_pid = SVC_PID if SVC_PID in pids else MSC_PID
        st = probe_usb_state(target_pid)
        if st == 'no_driver':
            LAST_ERROR = (f'libusb cannot open 054C:{target_pid:04X} ({MODE_HINT[target_pid]}). '
                          f'On Windows, use Zadig to give it the libusbK or WinUSB driver.')
            return None
        if st == 'hung':
            if not soft_done:
                soft_done = True
                reset_devices()
                continue
            LAST_ERROR = 'The USB connection is still stuck after a reset. Replug the USB cable.'
            return None

        if target_pid == MSC_PID:
            svc_attempted = True
        try:
            j = connect(timeout=timeout)
            if j is None:
                LAST_ERROR = ('Service mode 0x0336 did not appear. On Windows, use Zadig to give '
                              '054C:0336 the libusbK driver.')
            elif not health(j):
                LAST_ERROR = 'The service session failed its health check'
                try:
                    j.stop()
                except Exception:
                    pass
            else:
                LAST_ERROR = ''
                return j
        except Exception as e:
            LAST_ERROR = f'{type(e).__name__}: {e}'

        if i < attempts:
            reset_devices()
            timeout = min(timeout * 2, 180)
    return None
