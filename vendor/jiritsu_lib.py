#!/usr/bin/env python3
"""
jiritsu_lib.py - MSC auth -> 0x0336 ->  auth -> 

 probe/dump 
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
    """ PID """
    return [pid for pid in (MSC_PID, SVC_PID) if find(pid) is not None]


def reset_devices(settle=2.5, verbose=False):
    """USB 

     0x0336 / 0x0D29  reset 
    'NoneType' object has no attribute 'cmd'claim  stall
    
    """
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
                print(f'  reset 0x{pid:04x} : {type(e).__name__}: {e}')
        try:
            usb.util.dispose_resources(d)
        except Exception:
            pass
    if hit and settle > 0:
        deadline = time.monotonic() + settle
        time.sleep(min(0.05, settle))
        while True:
            if all(probe_usb_state(pid) == 'ok' for pid in hit):
                break
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            time.sleep(min(0.05, rem))
    return hit


class Jiritsu:
    """"""

    def __init__(self, auth, ch):
        self.auth = auth
        self.ch = ch

    # ----  ----
    def pkt(self, pfunc, data, retries=2, delay=0.6):
        """USB  GenericUsbException   MOUNT/
         5s 
        FORMAT/FIRMUP retries=0
        """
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

    # ---- Jiritsu  /tmp/jiritsu ----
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

    # ---- FileControl pFunc 0xff01----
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

    def file_delete(self, filename):
        fn = filename.encode('latin1')
        fn += b'\0' * (4 - len(fn) % 4)
        hdr = struct.pack('<HH', 3, len(fn))     # cmd=DELETE
        return self.pkt(0xff01, hdr + fn)

    # ---- MemoryDump pFunc 0xff03----
    def mem_dump(self, base, size):
        return self.pkt(0xff03, struct.pack('<II', base, size))

    def stop(self):
        try:
            self.auth.stop()
        except Exception:
            pass


def connect(timeout=90, verbose=True):
    """ Jiritsu  None"""
    usb_to = int(os.environ.get('CAM_USB_TIMEOUT', '15000'))
    dev = find(SVC_PID)
    if dev is None:
        msc = find(MSC_PID)
        if msc is None:
            if verbose:
                print('X  0x0D29 / 0x0336')
            return None
        msc.default_timeout = usb_to
        if verbose:
            print('MSC auth...')
        auth = SonySenserAuthDevice(GenericUsbDriver(UsbBackend(msc)))
        auth.start()
        auth.authenticate()
        try:
            usb.util.dispose_resources(msc)
        except Exception:
            pass
        if verbose:
            print(f'   0x0336 {timeout}s...')
        global LAST_ERROR
        deadline = time.monotonic() + max(0.0, timeout)
        poll = 0.05
        msc_gone = False
        while True:
            dev = find(SVC_PID)
            if dev is not None:
                break
            try:
                pids = scan_sony()
            except Exception:
                pids = [p for p in (MSC_PID, SVC_PID) if find(p) is not None]
            if SVC_PID in pids:
                dev = find(SVC_PID)
                if dev is not None:
                    break
            others = [p for p in pids if p not in (MSC_PID, SVC_PID)]
            if others:
                LAST_ERROR = f' USB {mode_hint(others)}'
                if verbose:
                    print(f'X 0x0336  ({LAST_ERROR.strip()})')
                return None
            if MSC_PID not in pids:
                msc_gone = True
            elif msc_gone:
                LAST_ERROR = f'0x{MSC_PID:04X}  0x0336'
                if verbose:
                    print(f'X {LAST_ERROR}')
                return None
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            time.sleep(min(poll, rem))
            poll = min(poll * 1.5, 0.20)
        if dev is None:
            LAST_ERROR = '0x0336 '
            if verbose:
                print('X 0x0336 ')
            return None
        if verbose:
            print('  0x0336 ')

    dev.default_timeout = usb_to
    if verbose:
        print('service auth...')
    auth = SonySenserAuthDevice(GenericUsbDriver(UsbBackend(dev)))
    auth.start()
    auth.authenticate()
    if verbose:
        print('  OK')
    return Jiritsu(auth, SonySenserDevice(auth.driver))


def health(j):
    """ Jiritsu  2.02 / 2.03"""
    dev = None
    for obj in (getattr(j, 'auth', None), getattr(j, 'ch', None), j):
        cand = getattr(getattr(getattr(obj, 'driver', obj), 'backend', None), 'dev', None)
        if cand is None:
            cand = getattr(obj, 'dev', None)
        if cand is not None and hasattr(cand, 'default_timeout'):
            dev = cand
            break
    orig_to = getattr(dev, 'default_timeout', None) if dev is not None else None
    cap_to = min(orig_to, 1500) if isinstance(orig_to, (int, float)) else 1500
    drv = getattr(getattr(j, 'ch', None), 'driver', None)
    orig_read = getattr(drv, 'read', None) if drv is not None else None

    def _capped_read(*args, **kwargs):
        if dev is not None:
            dev.default_timeout = cap_to
        try:
            return orig_read(*args, **kwargs)
        finally:
            if dev is not None:
                dev.default_timeout = orig_to

    try:
        if callable(orig_read):
            drv.read = _capped_read
        elif dev is not None:
            dev.default_timeout = cap_to
        st, _ = j.jiritsu(0x400d, retries=0)
        if isinstance(st, int) and st in (0, 0x10000006):
            return True
        j.jiritsu(15, b'\0/tmp/jiritsu/tmmc.jit\0', retries=0)
        st, _ = j.jiritsu(17, b'\0\xff\0', retries=0)
        if isinstance(st, int) and st == 0:
            return True
        fn = b'/version.txt\0\0\0\0'
        resp, d = j.pkt(0xff01, struct.pack('<HH', 2, len(fn)) + fn, retries=0)
        return resp == 1 and len(d) > 0
    except Exception:
        return False
    finally:
        if callable(orig_read):
            try:
                drv.read = orig_read
            except Exception:
                pass
        if dev is not None:
            try:
                dev.default_timeout = orig_to
            except Exception:
                pass


LAST_ERROR = ''


#  USB  PID
MODE_HINT = {
    0x0D29: ' MSC', 0x0D29: 'A7C MSC',
    0x0D96: 'MTP/PTP  ',
    0x0336: ' Senser',
    0x0994: 'HID ',
}


def scan_sony():
    """ 054C  PID"""
    devs = list(usb.core.find(find_all=True, idVendor=0x054c,
                              backend=libusb_backend()))
    return [d.idProduct for d in devs]


def mode_hint(pids=None):
    """ PID """
    pids = scan_sony() if pids is None else pids
    if not pids:
        return ''
    return ''.join(f'0x{p:04X} = {MODE_HINT.get(p, "")}' for p in pids)


def probe_usb_state(pid=None):
    """ USB  open

    ok       :   
    hung     :  claim   USB 
               /
    no_driver: libusb_open  NOT_SUPPORTED Windows 
               USBSTOR  Zadig  libusbK/WinUSB
    absent   : 
    """
    pid = pid or (SVC_PID if find(SVC_PID) is not None else MSC_PID)
    d = find(pid)
    if d is None:
        return 'absent'
    try:
        r = d.ctrl_transfer(0x80, 0x06, 0x0100, 0, 18, 2000)
        return 'ok' if len(r) >= 18 else 'hung'
    except NotImplementedError:
        # libusb_open  LIBUSB_ERROR_NOT_SUPPORTED(-12) pyusb 
        # NotImplementedError   libusb 
        # Windows  USBSTOR 
        return 'no_driver'
    except usb.core.USBError as e:
        # Windows: 13=EACCES()-12=NOT_SUPPORTED
        if getattr(e, 'errno', None) in (13, -12):
            return 'no_driver'
        return 'hung'
    except Exception:
        return 'hung'


def connect_hardened(attempts=4, timeout=60, verbose=True, verify=True):
    """

     USB  460 
    
    """
    global LAST_ERROR
    soft_done = False
    svc_attempted = False
    for i in range(1, attempts + 1):
        pids = present()
        if verbose:
            print(f'[ {i}/{attempts}] : '
                  f'{["0x%04x" % p for p in pids] or ""}')
        if not pids:
            others = [p for p in scan_sony() if p not in (MSC_PID, SVC_PID)]
            if others:
                if svc_attempted and 0x0994 in others:
                    LAST_ERROR = (
                        ' 0x0336 0x0994'
                        ' Zadig  054C:0336  libusbK  0D95'
                        ' USB '
                    )
                else:
                    LAST_ERROR = f' USB {mode_hint(others)}'
                if verbose:
                    print('  ' + LAST_ERROR)
                return None
            if wait_for(MSC_PID, 15) is None:
                LAST_ERROR = '0x0D29 / 0x0336 '
                continue
            pids = present()

        target_pid = SVC_PID if SVC_PID in pids else MSC_PID
        st = probe_usb_state(target_pid)
        if verbose:
            print(f'  USB  (0x{target_pid:04x}): {st}')
        if st == 'no_driver':
            role = ' Senser' if target_pid == SVC_PID else ' MSC'
            LAST_ERROR = (f'054C:{target_pid:04X}{role} libusb   '
                          f' Zadig  054C:{target_pid:04X}  libusbK/WinUSB')
            if verbose:
                print('  ' + LAST_ERROR)
            return None
        if st == 'hung':
            if not soft_done:
                soft_done = True
                if verbose:
                    print('     + clear_halt ')
                reset_devices(verbose=verbose)
                continue
            LAST_ERROR = (' USB '
                          '   USB ')
            if verbose:
                print('  ' + LAST_ERROR)
            return None

        if target_pid == MSC_PID:
            svc_attempted = True
        try:
            j = connect(timeout=timeout, verbose=verbose)
            if j is None:
                LAST_ERROR = ('0x0336  Zadig  '
                              '054C:0336  libusbK ')
            elif verify and not health(j):
                LAST_ERROR = 'health '
                try:
                    j.stop()
                except Exception:
                    pass
            else:
                LAST_ERROR = ''
                if verbose:
                    print('  ')
                return j
        except Exception as e:
            LAST_ERROR = f'{type(e).__name__}: {e}'

        if verbose:
            print(f'  : {LAST_ERROR}')
        if i < attempts:
            if verbose:
                print('   USB reset ')
            reset_devices(verbose=verbose)
            timeout = min(timeout * 2, 180)
    if verbose:
        print(f'X  {attempts} : {LAST_ERROR}')
    return None

