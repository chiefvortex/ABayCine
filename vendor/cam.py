"""
cam.py - Camera transport for ABayCine: file access and shell commands over the Sony service USB link.
"""
import os
import time

from camdata import PAYLOAD_DIR

PAYLOAD = os.path.join(PAYLOAD_DIR, 'libJit_exec.so')

REMOTE_DIR = '/tmp/jiritsu'
R_RUN = f'{REMOTE_DIR}/run.sh'
R_OUT = f'{REMOTE_DIR}/out.txt'
R_LIB = f'{REMOTE_DIR}/libJit.so'

SENTINEL = '__CAM_DONE__'
START_SENTINEL = '__CAM_START__'
NOT_FOUND = 0x10000006  # Jiritsu status: file does not exist

_conn = None


def C():
    global _conn
    if _conn is None:
        import atexit
        from jiritsu_lib import connect_hardened
        # MSC (0x0D29) auth switches the camera to service mode (0x0336); a failed
        # auth or health check gets a USB reset and another attempt.
        _conn = connect_hardened(attempts=4, timeout=60)
        if _conn is None:
            import jiritsu_lib as jl
            die(f'Cannot connect to the camera: {jl.LAST_ERROR or "unknown error"}\n'
                'Replug the USB cable and power-cycle the camera. On Windows, use Zadig to give '
                'the listed USB ID the libusbK or WinUSB driver.')
        atexit.register(_release)
    return _conn


def _reconnect(attempts=3, timeout=45):
    """Drop the stale handle and authenticate again. Returns True on success."""
    global _conn
    from jiritsu_lib import connect_hardened
    _release()
    _conn = connect_hardened(attempts=attempts, timeout=timeout)
    return _conn is not None


def _release():
    """Release the cached USB handle so the camera can be opened again."""
    global _conn
    if _conn is not None:
        try:
            _conn.stop()
        except Exception:
            pass
        _conn = None


def _probe_jiritsu_rw(j):
    """True if /tmp/jiritsu accepts a write (tmmc.jit may be absent on a mounted partition)."""
    probe_path = '/tmp/jiritsu/.mnt_probe'
    try:
        st_w, _ = j.write_file(probe_path, b'ok')
        if st_w == 0:
            try:
                j.delete_file(probe_path)
            except Exception:
                pass
            return True
    except Exception:
        pass
    return False


def ensure_mount():
    """Make sure /tmp/jiritsu (nflasha6) is mounted, sending JIRITSU_MOUNT (0x4002) if needed.

    FW 2.03 rejects pFunc 0xff01 FileControl here, so use Jiritsu (pFunc 0x40) file access.
    """
    j = C()
    st, _ = j.read_file('/tmp/jiritsu/tmmc.jit')
    if st == 0:
        return True
    if st == 0x10000006 and _probe_jiritsu_rw(j):
        return True
    st_m, _ = j.jiritsu(0x4002)
    time.sleep(0.6)
    st, _ = j.read_file('/tmp/jiritsu/tmmc.jit')
    if st == 0:
        return True
    if _probe_jiritsu_rw(j):
        return True
    print('/tmp/jiritsu is not writable, MOUNT returned '
          f'{("0x%08x" % st_m) if isinstance(st_m, int) else st_m}')
    return False


def die(msg):
    """Abort the current operation. Raises so library callers can report the failure."""
    raise RuntimeError(msg)


def _is_jiritsu_path(path):
    return path == '/tmp/jiritsu' or path.startswith('/tmp/jiritsu/')


def read(path):
    if _is_jiritsu_path(path):
        st, data = C().read_file(path)
        return (1 if st == 0 else st), data
    resp, data = C().file_read(path)
    return resp, data


def write(path, data):
    if _is_jiritsu_path(path):
        st, out = C().write_file(path, data)
        return (1 if st == 0 else st), out
    return C().file_write(path, data)


def deploy_payload(pad=0):
    """Upload libJit.so through Jiritsu write (16), after which the camera dlopens it.

    Zero padding changes the file size so that a repeated upload is dlopened again.
    """
    if not os.path.exists(PAYLOAD):
        die(f'Launcher payload is missing: {PAYLOAD}')
    ensure_mount()
    with open(PAYLOAD, 'rb') as f:
        blob = f.read() + b'\x00' * pad
    return C().write_file(R_LIB, blob)


def _clear_output():
    """Delete the previous out.txt. False if an old sentinel could still be read back."""
    try:
        st, _ = C().delete_file(R_OUT)
    except Exception:
        st = None
    if st in (0, NOT_FOUND):
        return True
    resp, d = read(R_OUT)
    return resp != 1 or not (START_SENTINEL.encode() in d or SENTINEL.encode() in d)


def _parse_output(data):
    """Split a finished out.txt into (exit_code, body). An unreadable exit code is -1."""
    body, _, tail = data.decode('utf-8', 'replace').rpartition(SENTINEL)
    _, started, rest = body.partition(START_SENTINEL)
    if started:
        body = rest[2:] if rest.startswith('\r\n') else rest.removeprefix('\n')
    code = tail.strip().split('\n')[0].strip()
    return (int(code) if code.isascii() and code.isdigit() else -1), body


def sh(cmd, timeout=25.0):
    """Run a shell command on the camera. Returns (exit_code, output).

    Negative codes are transport failures: -1 upload/launch, -2 timeout, -3 USB lost.
    """
    ensure_mount()

    script = f'#!/bin/sh\necho {START_SENTINEL}\n{cmd}\necho {SENTINEL}$?\n'

    if not _clear_output():
        return -1, f'Cannot clear previous output {R_OUT}'

    w_resp, _ = write(R_RUN, script.encode())
    if w_resp != 1:
        return -1, (f'Uploading the command script failed ({R_RUN} resp='
                    f'{("0x%08x" % w_resp) if isinstance(w_resp, int) else w_resp})')

    st, _ = deploy_payload(0)
    if not (isinstance(st, int) and st == 0):
        return -1, f'Uploading the launcher failed: status={("0x%08x" % st) if isinstance(st, int) else st}'

    # Give dlopen + fork + sh time to start before polling over USB
    time.sleep(0.9)

    t0 = time.time()
    tried = 0
    errors = 0
    started = False
    while time.time() - t0 < timeout:
        try:
            resp, d = read(R_OUT)
            errors = 0
        except Exception:
            # A USB drop does not stop the script: reconnect and keep polling out.txt
            errors += 1
            if errors == 2 and _reconnect():
                errors = 0
                continue
            if errors >= 4:
                return -3, f'USB connection lost while waiting for {R_OUT}'
            time.sleep(0.6)
            continue

        if resp == 1 and d:
            if SENTINEL.encode() in d:
                return _parse_output(d)
            if START_SENTINEL.encode() in d:
                started = True

        # Relaunch only while the script has not started: commands are not idempotent.
        if not started and time.time() - t0 > 3.0 and tried < 2:
            tried += 1
            st, _ = deploy_payload(pad=tried * 4)
            time.sleep(0.9)
        time.sleep(0.5)

    return -2, (f'Timed out after {timeout}s '
                f'(started={started}, relaunches={tried}, last launch status={st})')
