#!/usr/bin/env python3
"""
cam.py - ZV-E10 

:
  []
  cam.py info                      
  cam.py doctor                    
  cam.py parts [--probe]           
  cam.py backup [dev...] [--all]   
  cam.py restore <dev> [--confirm] [--force]   
  cam.py verify [dev...]           

  []
  cam.py cat <remote>              
  cam.py get <remote> [local]      
  cam.py put <local> <remote>      
  cam.py rm <remote>               
  cam.py hex <remote> [off] [len]  
  cam.py slice <dev> <off> <len> [local]   
  cam.py pull <remote_dir> <local_dir>     tar
  cam.py push <local_dir> <remote_dir>     tar

  []
  cam.py sh <command...>           
  cam.py shf <local_script>        
  cam.py run <local_bin> [args]     ARM 
  cam.py shell                      shell
  cam.py spawn "<cmd>" [log]       
  cam.py kill <pid|> [--confirm]  
  cam.py reboot [reboot|poweroff] --confirm  /
  cam.py watch "<cmd>" [] []        

  []
  cam.py ls [-l] [path]            
  cam.py lsr [root] [name]       find
  cam.py stat <path>               
  cam.py df                         df applet 
  cam.py ps                        
  cam.py mem                       
  cam.py dmesg [] []      
  cam.py irq []               
  cam.py log [--pull]              /log 
  cam.py snapshot                   evidence/snapshots/
  cam.py snapdiff [A] [B]          

  []
  cam.py diff <remoteA> <remoteB>  
  cam.py tail <remote> []      dd 
  cam.py grep <> <remote>        [-i]
  cam.py md5 <remote>               md5

  []
  cam.py caps [--refresh]           busybox  applet
  cam.py dev []               /proc/devices + /proc/misc + /dev
  cam.py modinfo <>            refcnt/holders/parameters
  cam.py sysfs <> []          sysfs --confirm
  cam.py setting [--backup]        / /settingBackup.bin

  []
  cam.py mount <dev> []       fs 
  cam.py umount <>
  cam.py sd                        SD 

  []
  cam.py raw <pfunc> [hexdata]      Senser  [--save] [--full]
  cam.py cmd <block> <code> [hex]  AdjustControl  [--save] [--full]
  cam.py jir <code> [hex]          Jiritsu  [--save] [--full]
  cam.py pf                         pFunc / 

  []
  cam.py reset                     USB 
  cam.py wait []                 

:
  cam.py sh "uname -a"
  cam.py shell
  cam.py caps --refresh
  cam.py dev liro
  cam.py modinfo liro
  cam.py dmesg 40 usb
  cam.py diff /setting/Backup.bin /setting/Backup.bak
  cam.py cmd 0x603 0x1 --save
  cam.py slice nflasha4 0x1ec00 0x400 ./mp.txt
  cam.py mount nflasha18
  cam.py get /version.txt ./ver.txt
"""
import hashlib
import os
import shlex
import struct
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from jiritsu_lib import connect  # noqa: E402
from camdata import BACKUP_DIR, DATA_ROOT, EVIDENCE_DIR, PAYLOAD_DIR  # noqa: E402

PAYLOAD = os.path.join(PAYLOAD_DIR, 'libJit_exec.so')

REMOTE_DIR = '/tmp/jiritsu'
R_RUN = f'{REMOTE_DIR}/run.sh'
R_OUT = f'{REMOTE_DIR}/out.txt'
R_LIB = f'{REMOTE_DIR}/libJit.so'

SENTINEL = '__CAM_DONE__'

#  B
PARTS = {
    'nflasha1':  (8323072,   'FAT12 '),
    'nflasha2':  (20971520,  '/setting'),
    'nflasha3':  (50331648,  '/system '),
    'nflasha4':  (12582912,  'MPR Flash Backup'),
    'nflasha5':  (62914560,  'WBI1 '),
    'nflasha6':  (16777216,  '/tmp/jiritsu'),
    'nflasha7':  (8388608,   '/ rootfs ext2'),
    'nflasha10': (12582912,  '/tmp + /etc'),
    'nflasha11': (524288000, '/log'),
    'nflasha12': (41943040,  '/cert'),
    'nflasha13': (4194304,   ''),
    'nflasha15': (314572800, '/usr ext2'),
    'nflasha16': (146800640, ''),
    'nflasha17': (104857600, ' FAT16'),
    'nflasha18': (20971520,  '/lens'),
    'nflasha23': (67108864,  ''),
    'nflashaB0': (2097152,   '"EXBL" '),
    'nflashaB1': (2097152,   ''),
}

# 
RESTORE_BLOCKED = {'nflasha5'}

_conn = None


def _hard_recover():
    """USB  usb_recover.py"""
    from jiritsu_lib import reset_devices
    return reset_devices(verbose=False)


def C():
    global _conn
    if _conn is None:
        import atexit
        from jiritsu_lib import connect_hardened
        #  0x0D95
        # connect_hardened   MSC auth   0x0336 
        #  auth   /version.txt    USB reset 
        print('', file=sys.stderr)
        _conn = connect_hardened(attempts=4, timeout=60, verbose=False)
        if _conn is None:
            import jiritsu_lib as jl
            die(f': {jl.LAST_ERROR or ""}\n'
                '  :  USB  USB '
                ' Zadig  PID  WinUSB/libusbK')
        atexit.register(_release)
    return _conn


def _reconnect(attempts=3, timeout=45):
    """ /tmp/jiritsu"""
    global _conn
    from jiritsu_lib import connect_hardened
    print('', file=sys.stderr)
    try:
        if _conn is not None:
            _conn.stop()
    except Exception:
        pass
    _conn = None
    _conn = connect_hardened(attempts=attempts, timeout=timeout, verbose=False)
    return _conn is not None


def _release():
    """ USB"""
    global _conn
    if _conn is not None:
        try:
            _conn.stop()
        except Exception:
            pass
        _conn = None


def _probe_jiritsu_rw(j):
    """ tmmc.jit  /tmp/jiritsu """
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
    """ /tmp/jiritsu nflasha6

     libJit.so  Jiritsu 
     0   JIRITSU_MOUNT(0x4002) 
    2.03  0xff01 Jiritsu 0x40 read_file/write_file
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
        print(' /tmp/jiritsu')
        return True
    if _probe_jiritsu_rw(j):
        return True
    print(f': /tmp/jiritsu MOUNT  '
          f'{("0x%08x" % st_m) if isinstance(st_m, int) else st_m}')
    return False


def die(msg, code=1):
    print(f': {msg}')
    sys.exit(code)


def md5(b):
    return hashlib.md5(b).hexdigest()


def human(n):
    return f'{n/1048576:.1f}MB' if n >= 1048576 else f'{n/1024:.0f}KB'


def _count_and_sample_diffs(a: bytes, b: bytes, max_samples: int = 32):
    if a == b:
        return 0, []
    la, lb = len(a), len(b)
    n = la if la < lb else lb
    cnt = abs(la - lb)
    samples = []
    mva = memoryview(a)
    mvb = memoryview(b)
    for base in range(0, n, 65536):
        end_outer = base + 65536
        if end_outer > n:
            end_outer = n
        if mva[base:end_outer].tobytes() == mvb[base:end_outer].tobytes():
            continue
        for sub in range(base, end_outer, 1024):
            end_sub = sub + 1024
            if end_sub > end_outer:
                end_sub = end_outer
            sa = mva[sub:end_sub].tobytes()
            sb = mvb[sub:end_sub].tobytes()
            if sa == sb:
                continue
            if len(samples) < max_samples:
                for off, (ba, bb) in enumerate(zip(sa, sb), sub):
                    if ba != bb:
                        cnt += 1
                        if len(samples) < max_samples:
                            samples.append((off, ba, bb))
            else:
                cnt += sum(1 for ba, bb in zip(sa, sb) if ba != bb)
    return cnt, samples


# ----------------  ----------------
#  busybox applet caps 
#  .cam_state.json df

STATE_FILE = os.path.join(DATA_ROOT, '.cam_state.json')


def _load_state():
    try:
        import json
        with open(STATE_FILE, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def _save_state(st):
    import json
    try:
        parent = os.path.dirname(STATE_FILE)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(STATE_FILE, 'w', encoding='utf-8') as f:
            json.dump(st, f, indent=1, ensure_ascii=False)
    except Exception:
        pass


# ----------------  IO ----------------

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


def read_or_die(path):
    resp, data = read(path)
    if resp != 1:
        die(f' {path} (resp={resp})')
    return data


_C_CODE = C.__code__


def _rm_jiritsu_tmp(path):
    if _conn is None and getattr(C, '__code__', None) is _C_CODE:
        return
    try:
        C().delete_file(path)
    except BaseException:
        pass


def _parse_size_field(val):
    if not val or val in ('MISSING', 'OK'):
        return None
    if val.isdigit():
        return int(val)
    toks = val.split()
    if len(toks) >= 5 and toks[4].isdigit():
        return int(toks[4])
    return None


# ----------------  ----------------

def cmd_info():
    j = C()
    print('==  ==')
    ver = read('/version.txt')
    need_ver = (ver[0] != 1)
    size_query = (
        'for f in /usr/bin/im.elf /usr/lib/libJiritsu.so; do '
        'if [ -e "$f" ]; then '
        'echo "__SZ__:$f:$(ls -lnL "$f" 2>/dev/null || ls -ln "$f" 2>/dev/null '
        '|| stat -c %s "$f" 2>/dev/null || wc -c < "$f" 2>/dev/null || echo OK)"; '
        'else echo "__SZ__:$f:MISSING"; fi; done'
    )
    sh_sizes = {}
    sh_ran = False

    def _run_info_sh(include_ver):
        nonlocal ver, sh_ran
        sh_ran = True
        cmd = (
            f'echo __VER_B__; cat /version.txt 2>/dev/null; echo __VER_E__; {size_query}'
            if include_ver else size_query
        )
        code, out = sh(cmd, timeout=8.0)
        if code == 0 and out:
            if include_ver and '__VER_B__' in out and '__VER_E__' in out:
                vb = out.find('__VER_B__') + len('__VER_B__')
                ve = out.find('__VER_E__', vb)
                if ve >= vb:
                    vtxt = out[vb:ve].strip()
                    if vtxt:
                        ver = (1, vtxt.encode('latin1', 'replace'))
            for ln in out.splitlines():
                if ln.startswith('__SZ__:'):
                    rest = ln[len('__SZ__:'):]
                    if ':' in rest:
                        k, v = rest.split(':', 1)
                        sh_sizes[k.strip()] = v.strip()

    if need_ver:
        _run_info_sh(include_ver=True)

    if ver[0] == 1:
        print(f'  : {ver[1].decode("latin1").strip()}')
    else:
        print('  : ( /version.txt)')

    st, _ = j.jiritsu(0x400d)
    print(f'  Jiritsu:  {"0x%08x" % st if isinstance(st, int) else st}')

    print('\n==  ==')
    ensure_mount()
    for p, note in [('/tmp/jiritsu/tmmc.jit', 'Jiritsu '),
                    ('/tmp/jiritsu/libJit.so', 'JIT '),
                    ('/usr/bin/im.elf', ''),
                    ('/usr/lib/libJiritsu.so', '')]:
        if _is_jiritsu_path(p):
            resp, d = read(p)
            state = f'{human(len(d))}' if resp == 1 else ''
        else:
            if not sh_ran:
                _run_info_sh(include_ver=False)
            sz_val = sh_sizes.get(p)
            sz_num = _parse_size_field(sz_val)
            if sz_num is not None:
                state = f'{human(sz_num)}'
            elif sz_val in ('OK', 'MISSING') or (sz_val is not None and sz_val != ''):
                state = ''
            else:
                state = '0xff01' if ver[0] == 128 else ''
        print(f'  {p:32s} {state:10s} {note}')

    print('\n==  ==')
    total = 0
    for dev, (size, note) in PARTS.items():
        print(f'  {dev:12s} {human(size):>9s}  {note}')
        total += size
    print(f'  {"":12s} {human(total):>9s}')


def cmd_parts(probe=False):
    if not probe:
        for dev, (size, note) in PARTS.items():
            print(f'{dev:12s} {size:>12d} {human(size):>9s}  {note}')
        return
    print(f'{"dev":12s} {"size(B)":>12s} {"MB":>8s}  head')
    phdr_tmp = f'{REMOTE_DIR}/_phdr.bin'
    ph1_tmp = f'{REMOTE_DIR}/_ph1.bin'
    dev_list = ' '.join(shlex.quote(d) for d in PARTS)
    script = (
        f'rm -f {phdr_tmp} {ph1_tmp}; : > {phdr_tmp}; '
        'cat /proc/partitions 2>/dev/null; '
        'echo __PARTS_END__; '
        f'for d in {dev_list}; do '
        f'if [ -e "/dev/$d" ] && busybox dd if="/dev/$d" of={ph1_tmp} bs=8 count=1 2>/dev/null; then '
        f'n=$(wc -c < {ph1_tmp} 2>/dev/null); set -- $n; n=${{1:-0}}; '
        f'cat {ph1_tmp} >> {phdr_tmp}; '
        'sz=""; [ -r "/sys/class/block/$d/size" ] && sz=$(cat "/sys/class/block/$d/size" 2>/dev/null); '
        'set -- $sz; sz=${1:-}; '
        'echo "OK $d $n $sz"; '
        'else echo "MISS $d"; fi; '
        f'done; rm -f {ph1_tmp}'
    )
    code, out = sh(script, timeout=30.0)
    if code != 0 or '__PARTS_END__' not in out:
        _rm_jiritsu_tmp(phdr_tmp)
        for dev, (size, _note) in PARTS.items():
            print(f'{dev:12s} {size:>12d} {size/1048576:>8.1f}  (probe unavailable: exit={code})')
        return

    resp, phdr_blob = read(phdr_tmp)
    _rm_jiritsu_tmp(phdr_tmp)
    if resp != 1:
        phdr_blob = b''

    part_sec, status_sec = out.split('__PARTS_END__', 1)
    proc_sizes = {}
    for line in part_sec.splitlines():
        toks = line.split()
        if len(toks) >= 4 and toks[2].isdigit():
            proc_sizes[toks[3]] = int(toks[2]) * 1024

    dev_info = {}
    pos = 0
    for line in status_sec.splitlines():
        toks = line.split()
        if not toks:
            continue
        if toks[0] == 'OK' and len(toks) >= 3:
            dname = toks[1]
            nbytes = int(toks[2]) if toks[2].isdigit() else 0
            sys_sec = int(toks[3]) * 512 if len(toks) >= 4 and toks[3].isdigit() else None
            hdr = phdr_blob[pos:pos + nbytes] if resp == 1 else b''
            pos += nbytes
            dev_info[dname] = (True, hdr, sys_sec)
        elif toks[0] == 'MISS' and len(toks) >= 2:
            dev_info[toks[1]] = (False, b'', None)

    for dev, (fallback_sz, _note) in PARTS.items():
        ok, hdr, sys_sz = dev_info.get(dev, (False, b'', None))
        if not ok:
            print(f'{dev:12s}  missing')
            continue
        sz = proc_sizes.get(dev)
        if sz is None:
            sz = sys_sz if sys_sz is not None else fallback_sz
        head_str = hdr[:8].hex() if resp == 1 else f'resp={resp}'
        print(f'{dev:12s} {sz:>12d} {sz/1048576:>8.1f}  {head_str}')


def cmd_backup(devs, all_=False):
    os.makedirs(BACKUP_DIR, exist_ok=True)
    targets = list(PARTS) if all_ else (devs or ['nflasha4', 'nflasha6', 'nflasha7', 'nflasha15'])
    print(f' {len(targets)}  -> {BACKUP_DIR}')
    for dev in targets:
        if dev not in PARTS:
            print(f'  ? {dev} ')
            continue
        t0 = time.time()
        resp, d = read(f'/dev/{dev}')
        if resp != 1 or not d:
            print(f'  X {dev}: resp={resp}')
            continue
        out = os.path.join(BACKUP_DIR, f'{dev}.bin')
        open(out, 'wb').write(d)
        print(f'  OK {dev:12s} {len(d):>11d}B {human(len(d)):>9s} '
              f'{time.time()-t0:5.1f}s  md5={md5(d)}')


def cmd_restore(dev, confirm=False, force=False):
    if dev in RESTORE_BLOCKED:
        die(f'{dev} ')
    local = os.path.join(BACKUP_DIR, f'{dev}.bin')
    if not os.path.exists(local):
        die(f': {local}')
    with open(local, 'rb') as f:
        blob = f.read()
    print(f' {len(blob)}B  md5={md5(blob)}')

    resp, cur = read(f'/dev/{dev}')
    if resp != 1:
        die(f' resp={resp}')
    print(f' {len(cur)}B  md5={md5(cur)}')
    if len(cur) != len(blob):
        die('')

    diffs, _ = _count_and_sample_diffs(cur, blob)
    if diffs == 0:
        if not force:
            print(' --force ')
            return
        print('--force ')
    else:
        print(f' {diffs}B')

    if not confirm:
        print(' --confirm ')
        return

    print(f' {len(blob)}B ...')
    t0 = time.time()
    resp, _ = write(f'/dev/{dev}', blob)
    print(f'  resp={resp} ({time.time()-t0:.1f}s)')
    if resp != 1:
        die('')
    resp, back = read(f'/dev/{dev}')
    ok = resp == 1 and back == blob
    print(f'   md5={md5(back)}  : {ok}')
    if not ok:
        die('', 2)


def cmd_verify(devs):
    targets = devs or [d for d in PARTS if os.path.exists(os.path.join(BACKUP_DIR, f'{d}.bin'))]
    print(f' {len(targets)} ')
    existing = [d for d in targets if os.path.exists(os.path.join(BACKUP_DIR, f'{d}.bin'))]
    remote_md5 = {}
    batch_dt = 0.0
    if existing:
        dev_args = ' '.join(shlex.quote(f'/dev/{d}') for d in existing)
        t_batch = time.time()
        code_md5, out_md5 = sh(
            'if busybox md5sum </dev/null >/dev/null 2>&1; then '
            f'busybox md5sum {dev_args} 2>/dev/null; '
            'elif md5sum </dev/null >/dev/null 2>&1; then '
            f'md5sum {dev_args} 2>/dev/null; fi',
            timeout=180.0,
        )
        batch_dt = (time.time() - t_batch) / max(len(existing), 1)
        if code_md5 >= 0 and out_md5:
            for line in out_md5.splitlines():
                parts = line.strip().split(None, 1)
                if len(parts) == 2 and len(parts[0]) == 32:
                    digest = parts[0].lower()
                    if all(c in '0123456789abcdef' for c in digest):
                        p = parts[1].strip()
                        if p.startswith('*'):
                            p = p[1:]
                        if p.startswith('/dev/'):
                            remote_md5[p[5:]] = digest

    bad = 0
    for dev in targets:
        local = os.path.join(BACKUP_DIR, f'{dev}.bin')
        if not os.path.exists(local):
            print(f'  - {dev:12s} ')
            continue
        with open(local, 'rb') as f:
            old = f.read()
        local_digest = md5(old)
        rmd5 = remote_md5.get(dev)
        if rmd5 is not None and rmd5 == local_digest:
            print(f'  OK {dev:12s} {human(len(old)):>9s}   [{batch_dt:.1f}s]')
            continue
        t0 = time.time()
        resp, new = read(f'/dev/{dev}')
        if resp != 1:
            if rmd5 is not None and rmd5 != local_digest:
                print(f'  ! {dev:12s}  md5={rmd5} (resp={resp})')
            else:
                print(f'  X {dev:12s} resp={resp}')
            bad += 1
            continue
        diff = _count_and_sample_diffs(old, new)[0] if len(old) == len(new) else -1
        if diff == 0:
            print(f'  OK {dev:12s} {human(len(old)):>9s}   [{time.time()-t0:.1f}s]')
        else:
            print(f'  ! {dev:12s}  {diff}B')
            bad += 1
    return bad


def cmd_cat(path):
    resp, d = read(path)
    if resp != 1:
        die(f' resp={resp}')
    sys.stdout.buffer.write(d)


def cmd_get(remote, local=None):
    resp, d = read(remote)
    if resp != 1:
        die(f' resp={resp}')
    local = local or os.path.basename(remote)
    open(local, 'wb').write(d)
    print(f'{remote} -> {local}  {len(d)}B  md5={md5(d)}')


def cmd_put(local, remote):
    if not os.path.exists(local):
        die(f': {local}')
    blob = open(local, 'rb').read()
    t0 = time.time()
    resp, _ = write(remote, blob)
    print(f'{local} -> {remote}  {len(blob)}B  resp={resp}  ({time.time()-t0:.1f}s)')
    if resp != 1:
        die('')


def cmd_rm(remote):
    st, _ = C().delete_file(remote)
    print(f' {remote}: status={"0x%08x" % st if isinstance(st, int) else st}')


# ----------------  ----------------

def deploy_payload(pad=0):
    """pad 

    :  Jiritsu write(16)adj_cmd_set_file2
     open+write  /tmp/jiritsu/libJit.so  dlopen
     0xff01 FileControl 
    """
    if not os.path.exists(PAYLOAD):
        die(f': {PAYLOAD} build_exec_payload.py ')
    ensure_mount()
    blob = open(PAYLOAD, 'rb').read() + b'\x00' * pad
    j = C()
    j.select(R_LIB)
    st, _ = j.jiritsu(16, b'\0\xff\0' + blob)
    return st, len(blob)


def sh(cmd, timeout=25.0):
    """ (exit_code, output)"""
    C()
    ensure_mount()

    script = '#!/bin/sh\n' + cmd + f'\necho {SENTINEL}$?\n'

    # 
    try:
        C().delete_file(R_OUT)
    except Exception:
        pass

    w_resp, _ = write(R_RUN, script.encode())
    if w_resp != 1:
        return -1, (f' ({R_RUN} resp='
                    f'{("0x%08x" % w_resp) if isinstance(w_resp, int) else w_resp})')

    st, size = deploy_payload(0)
    if not (isinstance(st, int) and st == 0):
        return -1, f' status={("0x%08x" % st) if isinstance(st, int) else st}'

    # dlopen + fork + sh  USB 
    time.sleep(0.9)

    t0 = time.time()
    tried = 0
    errors = 0
    while time.time() - t0 < timeout:
        try:
            resp, d = read(R_OUT)
            errors = 0
        except Exception:
            #  USB out.txt 
            errors += 1
            if errors == 2 and _reconnect():
                errors = 0
                continue
            if errors >= 4:
                return -3, 'USB  out.txt '
            time.sleep(0.6)
            continue

        if resp == 1 and d and SENTINEL.encode() in d:
            text = d.decode('utf-8', 'replace')
            idx = text.rfind(SENTINEL)
            body = text[:idx]
            tail = text[idx + len(SENTINEL):].strip()
            try:
                code = int(tail.split('\n')[0])
            except Exception:
                code = 0
            return code, body

        # 3  -> 
        if time.time() - t0 > 3.0 and tried < 2:
            tried += 1
            deploy_payload(pad=tried * 4)
            time.sleep(0.9)
        time.sleep(0.5)

    return -2, (f' {timeout}s\n'
                '   dlopen '
                ' \n'
                '   run.sh   cam.py cat /tmp/jiritsu/run.sh ')


def cmd_sh(args):
    timeout = 25.0
    rest = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in ('-t', '--timeout') and i + 1 < len(args):
            try:
                timeout = float(args[i + 1])
            except ValueError:
                die('-t : cam.py sh -t 120 "tar czf ..."')
            i += 2
            continue
        rest.append(a)
        i += 1
    if not rest:
        die(': cam.py sh [-t ] "<>"')
    cmd = ' '.join(rest)
    code, out = sh(cmd, timeout=timeout)
    if out:
        sys.stdout.write(out)
        if not out.endswith('\n'):
            sys.stdout.write('\n')
    print(f'[exit={code}]')
    return 0 if code == 0 else 1


def cmd_shf(path):
    if not os.path.exists(path):
        die(f': {path}')
    return cmd_sh([open(path, 'r', encoding='utf-8').read()])


# ----------------  ----------------

def cmd_doctor():
    ok = True
    print('== 1.  ==')
    try:
        j = C()
        st, _ = j.jiritsu(0x400d)
        print(f'   OK    GET_VERSION={"0x%08x" % st if isinstance(st, int) else st}')
    except SystemExit:
        raise
    except Exception as e:
        print(f'  : {type(e).__name__}: {e}')
        print('  ->  python usb_recover.py')
        return 1

    print('\n== 2.  ==')
    resp, d = read('/version.txt')
    if resp != 1:
        code, out = sh('cat /version.txt 2>/dev/null', timeout=8.0)
        if code == 0 and out.strip():
            resp, d = 1, out.strip().encode('latin1')
    if resp == 1:
        print(f'  {d.decode("latin1").strip()}')
    else:
        print('  X  /version.txt')
        ok = False

    print('\n== 3. Jiritsu  ==')
    resp, d = read('/tmp/jiritsu/tmmc.jit')
    if resp == 1:
        print(f'  tmmc.jit   {len(d)}B')
    else:
        print(f'  tmmc.jit  status={("0x%08x" % resp) if isinstance(resp, int) else resp}')
    resp, d = read(R_LIB)
    print(f'  libJit.so {(" " + str(len(d)) + "B") if resp == 1 else ""}')

    print('\n== 4.  ==')
    if not os.path.isdir(BACKUP_DIR):
        print('  X ')
        ok = False
    else:
        files = sorted(f for f in os.listdir(BACKUP_DIR) if f.endswith('.bin'))
        print(f'   {len(files)} ')
        missing = [d for d in ('nflasha7', 'nflasha15', 'nflasha6', 'nflasha4')
                   if not os.path.exists(os.path.join(BACKUP_DIR, f'{d}.bin'))]
        if missing:
            print(f'  ! : {missing}')
            ok = False
        else:
            print('   (7/15/6/4)')

    print('\n== 5.  ==')
    if os.path.exists(PAYLOAD):
        print(f'  OK {PAYLOAD} ({os.path.getsize(PAYLOAD)}B)')
    else:
        print(f'  ! : {PAYLOAD}')
        ok = False

    print('\n== 6.  ==')
    try:
        probe = f'{REMOTE_DIR}/.doctor'
        resp, _ = write(probe, b'ok')
        if resp == 1:
            C().delete_file(probe)
            print('   OK')
        else:
            print(f'  X  resp={resp}')
            ok = False
    except Exception as e:
        print(f'  X {type(e).__name__}: {e}')
        ok = False

    print('\n' + ('' if ok else ''))
    return 0 if ok else 1


# ----------------  ----------------

STAGE = '/log/camtool'          # nflasha11500MB


def _sh(cmd, timeout=40.0, quiet=False):
    code, out = sh(cmd, timeout=timeout)
    if not quiet:
        sys.stdout.write(out)
        if out and not out.endswith('\n'):
            sys.stdout.write('\n')
    return code, out


def cmd_ls(args):
    flags = [a for a in args if a.startswith('-')]
    paths = [a for a in args if not a.startswith('-')]
    p = paths[0] if paths else '/'
    _sh(f'ls {" ".join(flags)} {p}')


def cmd_stat(path):
    _sh(f'ls -l {path}')


def cmd_df():
    """

     busybox  df applet caps 
     df  + 
    """
    caps = _load_state().get('caps') or {}
    if caps.get('df'):
        code, out = sh('df 2>&1')
        if code == 0 and 'not found' not in out:
            sys.stdout.write(out)
            return
    code, mounts = sh('cat /proc/mounts', timeout=30)
    mnt = {}
    for line in mounts.splitlines():
        p = line.split()
        if len(p) >= 4 and p[0].startswith('/dev/'):
            #  nflasha10  /tmp  /etc
            mnt.setdefault(p[0].split('/')[-1], []).append((p[1], p[2], p[3]))
    print('busybox  df + ')
    print(f'{"":12s} {"":>9s}  {"":22s} {"":6s} ')
    total = 0
    for dev, (size, note) in PARTS.items():
        ms = mnt.get(dev)
        if ms:
            mp = ','.join(m for m, _, _ in ms)
            fs = ms[0][1]
            rw = 'rw' if 'rw' in ms[0][2].split(',') else 'ro'
        else:
            mp, fs, rw = '-', '-', '-'
        print(f'{dev:12s} {human(size):>9s}  {mp:22s} {fs:6s} {rw}')
        total += size
    print(f'{"":12s} {human(total):>9s}')


def cmd_ps():
    _sh('ps')


def cmd_mem():
    _sh('cat /proc/meminfo')


def cmd_dmesg(n=60, pattern=None):
    """pattern  usb / jiritsu / liro"""
    code, out = sh('dmesg', timeout=40)
    lines = out.rstrip('\n').split('\n')
    if pattern:
        lines = [l for l in lines if pattern.lower() in l.lower()]
        print(f' "{pattern}" {len(lines)} ')
    for line in lines[-n:]:
        print(line)


def cmd_mount(args):
    """ /tmp/mnt_<dev>"""
    rw = '--rw' in args
    args = [a for a in args if not a.startswith('--')]
    if not args:
        die(': cam.py mount <dev> [] [--rw]  : cam.py mount nflasha1')
    dev = args[0]
    mnt = args[1] if len(args) > 1 else f'/tmp/mnt_{dev.replace("/dev/", "")}'
    if not dev.startswith('/dev/'):
        dev = '/dev/' + dev

    #  2KB 
    _sh(f'mkdir -p {STAGE}', quiet=True)
    _sh(f'dd if={dev} of={STAGE}/head.bin bs=1024 count=2 2>/dev/null', quiet=True)
    resp, head = read(f'{STAGE}/head.bin')
    if resp != 1:
        die(f' {dev} ')

    if head[:3] == b'\xeb\x3c\x90' or b'FAT' in head[:80]:
        fstype = 'vfat'
    elif len(head) > 1082 and head[1080:1082] == b'\x53\xef':
        fstype = 'ext2'
    else:
        fstype = 'vfat'
        print(f' {fstype} ')

    opts = 'rw,sync' if rw else 'ro'
    print(f'{dev} -> {mnt}  ={fstype} ={opts}'
          + ('' if rw else '    --rw'))
    code, out = _sh(f'mkdir -p {mnt} && mount -t {fstype} -o {opts} {dev} {mnt}')
    if code == 0:
        _sh(f'ls {mnt}')


def cmd_umount(mnt):
    _sh(f'umount {mnt}')


def cmd_sd():
    """SD """
    code, out = sh('cat /proc/partitions')
    lines = [l for l in out.split('\n') if 'mmc' in l]
    if not lines:
        print(' mmc ')
        return
    print('== mmc  ==')
    for l in lines:
        print('  ' + l.strip())
    code, out = sh('cat /proc/mounts')
    mounted = [l for l in out.split('\n') if '/dev/mmc' in l]
    if mounted:
        print('\n==  ==')
        for l in mounted:
            print('  ' + l.split()[0] + ' -> ' + l.split()[1])
    else:
        print('\n cam.py mount mmca10p1 /tmp/sd ')


# ----------------  ----------------

CAP_CMDS = [
    'sh', 'ls', 'cat', 'cp', 'mv', 'rm', 'mkdir', 'rmdir', 'ln', 'chmod', 'chown',
    'touch', 'dd', 'tar', 'gzip', 'gunzip', 'zcat', 'sed', 'grep', 'egrep', 'fgrep',
    'ps', 'kill', 'pidof', 'dmesg', 'top', 'vmstat', 'sync', 'date', 'sleep', 'usleep',
    'mount', 'umount', 'mknod', 'mktemp', 'ping', 'ifconfig', 'route', 'insmod',
    'rmmod', 'lsmod', 'sysctl', 'mkdosfs', 'dosfsck', 'cpio', 'hostname', 'login',
    'df', 'du', 'free', 'wc', 'head', 'tail', 'tr', 'awk', 'find', 'id', 'vi',
    'sort', 'uniq', 'nc', 'netstat', 'wget', 'flash_erase', 'nandwrite', 'i2cget',
    'i2cset', 'i2cdetect', 'devmem', 'hexdump', 'od', 'md5sum',
]


def cmd_caps(refresh=False):
    """ .cam_state.json

    
      1. `busybox --list`   busybox  applet
      2. /bin /sbin /usr/bin /usr/sbin  ps  busybox 
     sh  `command` `command -v`  not found
    """
    st = _load_state()
    caps = None if refresh else st.get('caps')
    if not caps:
        code, out = sh('busybox --list; echo __BIN__; ls /bin /sbin /usr/bin /usr/sbin 2>/dev/null',
                       timeout=60)
        names = set()
        for line in out.splitlines():
            line = line.strip()
            if (not line or line.startswith('/') or line.endswith(':')
                    or line.startswith('[') or line.startswith('__')):
                continue
            names.add(line)
        if not names:
            die(f'exit={code}')
        caps = {n: True for n in names}
        st['caps'] = caps
        _save_state(st)
        print(f' .cam_state.json {len(names)} ')
    have = [c for c in CAP_CMDS if caps.get(c)]
    miss = [c for c in CAP_CMDS if not caps.get(c)]
    print(f'  {len(have)}: ' + ' '.join(have))
    print(f'  {len(miss)}: ' + ' '.join(miss))
    extra = sorted(set(caps) - set(CAP_CMDS))
    if extra:
        print(f'\n{len(extra)}: ' + ' '.join(extra))


def cmd_dev(pattern=None):
    """/proc/devices + /proc/misc + /dev"""
    script = ("echo '== /proc/devices =='; cat /proc/devices; "
              "echo '== /proc/misc =='; cat /proc/misc 2>&1; "
              "echo '== /dev =='; ls -l /dev")
    code, out = sh(script, timeout=40)
    if pattern:
        lines = [l for l in out.splitlines() if pattern.lower() in l.lower()]
        print('\n'.join(lines) if lines else f' "{pattern}"')
        return
    sys.stdout.write(out)
    if not out.endswith('\n'):
        sys.stdout.write('\n')


def cmd_modinfo(name):
    """refcnt / holders / parametersliro """
    script = (f"echo '== {name} =='; echo -n 'refcnt: '; cat /sys/module/{name}/refcnt 2>&1; "
              f"echo '-- holders --'; ls /sys/module/{name}/holders 2>&1; "
              f"echo '-- parameters --'; ls /sys/module/{name}/parameters 2>&1; "
              f"for f in /sys/module/{name}/parameters/*; do "
              f"[ -f $f ] && {{ echo -n \"$f = \"; cat $f 2>&1; echo; }}; done")
    _sh(script, timeout=40)


def cmd_setting(args):
    """ /setting--backup  evidence/setting/<>/"""
    if '--backup' not in args:
        _sh('ls -l /setting')
        return
    stamp = time.strftime('%Y%m%d_%H%M%S')
    outdir = os.path.join(EVIDENCE_DIR, 'setting', stamp)
    os.makedirs(outdir, exist_ok=True)
    print(f' /setting -> {outdir}')
    for name in ('Backup.bin', 'Backup.bak', 'DmmConfig.bin', 'kemco.txt', 'ulogio.bin'):
        resp, d = read(f'/setting/{name}')
        if resp != 1:
            print(f'  X {name:14s} resp={resp}')
            continue
        open(os.path.join(outdir, name), 'wb').write(d)
        print(f'  OK {name:14s} {len(d):>9d}B  md5={md5(d)}')
    a = os.path.join(outdir, 'Backup.bin')
    b = os.path.join(outdir, 'Backup.bak')
    if os.path.exists(a) and os.path.exists(b):
        x, y = open(a, 'rb').read(), open(b, 'rb').read()
        print()
        if len(x) != len(y):
            print(f'Backup.bin({len(x)}B) vs .bak({len(y)}B): ')
        else:
            diffs = [i for i in range(len(x)) if x[i] != y[i]]
            print(f'Backup.bin vs .bak:  {len(x)}B {len(diffs)}B')
            if diffs:
                i = diffs[0]
                print(f'   @0x{i:x}  bin={x[i]:02x}  bak={y[i]:02x}')
                print(f'   0x{diffs[0]:x} .. 0x{diffs[-1]:x}')


def _run(cmd, timeout=60):
    """ (rc, text) Windows  GBK UTF-8 """
    import subprocess
    r = subprocess.run(cmd, capture_output=True, timeout=timeout)
    raw = (r.stdout or b'') + (r.stderr or b'')
    for enc in ('gbk', 'utf-8'):
        try:
            return r.returncode, raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return r.returncode, raw.decode('latin1')


def _pnp_restart():
    """Windows 

     True=False=
    """
    rc, out = _run(['powershell', '-NoProfile', '-Command',
                    "Get-PnpDevice -PresentOnly | ? {$_.InstanceId -like '*VID_054C*'} "
                    "| % {$_.InstanceId}"], timeout=40)
    ids = [l.strip() for l in out.splitlines() if l.strip()]
    if not ids:
        print(f'   PnP rc={rc}')
        return False
    for iid in ids:
        rc, msg = _run(['pnputil', '/restart-device', iid], timeout=60)
        tail = [l for l in msg.strip().splitlines() if l.strip()]
        print(f'  restart {iid}: {tail[-1] if tail else "?"}')
        if '' in msg or 'Access is denied' in msg or rc != 0:
            print('    PowerShell :')
            print(f'     pnputil /restart-device "{iid}"')
            return False
    time.sleep(3)
    return True


def cmd_wait(timeout=120):
    """ / """
    from jiritsu_lib import present, probe_usb_state, mode_hint
    t0 = time.time()
    last = None
    print(f' {timeout}s')
    while time.time() - t0 < timeout:
        p = present()
        st = probe_usb_state() if p else 'absent'
        if st != last:
            print(f'[{time.time()-t0:5.1f}s] ={["0x%04x" % x for x in p] or ""}'
                  f'  ={st}')
            last = st
        if st in ('ok', 'unknown'):
            print('' + ('' if st == 'unknown' else ''))
            return 0
        time.sleep(1.0)
    print(f'={last}')
    hint = mode_hint()
    if hint:
        print(f' {hint}')
    if last == 'no_driver':
        print('  Windows USBSTORlibusb '
              ' Zadig  054C:0D95  libusbK/WinUSB')
    elif last == 'absent':
        print(' Windows  USB ()'
              ' USB ')
    return 1


def cmd_reset():
    """USB """
    from jiritsu_lib import present, probe_usb_state, reset_devices
    print(f': {["0x%04x" % p for p in present()] or ""}'
          f'  ={probe_usb_state()}')
    hit = reset_devices(verbose=True)
    print(f': {["0x%04x" % p for p in hit] or ""}')
    time.sleep(1.0)
    st = probe_usb_state()
    print(f': {["0x%04x" % p for p in present()] or ""}  ={st}')
    if st == 'hung':
        print(' libusb  Windows ')
        if _pnp_restart():
            time.sleep(2)
            st = probe_usb_state()
            print(f'={st}' + ('' if st == 'ok' else ''))
        if st != 'ok':
            print('  USB  USB ')



# ----------------  ----------------

def cmd_slice(dev, offset, length, local=None):
    """ 500MB """
    if not dev.startswith('/dev/'):
        dev = '/dev/' + dev
    offset, length = _int(offset), _int(length)
    skip = offset // 512
    lead = offset % 512
    count = (lead + length + 511) // 512
    out = f'{STAGE}/slice.bin'
    _sh(f'mkdir -p {STAGE}', quiet=True)
    code, _ = _sh(f'dd if={dev} of={out} bs=512 skip={skip} count={count} 2>/dev/null', quiet=True)
    resp, d = read(out)
    if resp != 1:
        die('')
    d = d[lead:lead + length]
    local = local or 'slice.bin'
    open(local, 'wb').write(d)
    print(f'{dev}[{offset:#x}:+{len(d)}] -> {local}  md5={md5(d)}')


def _int(v):
    """CLI  int"""
    return v if isinstance(v, int) else int(str(v), 0)


def cmd_hex(remote, offset=0, length=256):
    """ dd """
    offset, length = _int(offset), _int(length)
    if offset < 0:
        offset = 0
    if length <= 0:
        return
    tmp = f'{REMOTE_DIR}/_hex.bin'
    if length <= 256 * 1024 and remote != tmp:
        qremote = shlex.quote(remote)
        skip = offset // 512
        rem = offset % 512
        count = (rem + length + 511) // 512
        script = (
            f'rm -f {tmp}; '
            f'if [ ! -e {qremote} ]; then echo __HEX_ERR__:MISSING; '
            f'elif busybox dd if={qremote} of={tmp} bs=512 skip={skip} count={count} 2>/dev/null; '
            f'then echo __HEX_OK__; '
            f'else rm -f {tmp}; echo __HEX_ERR__:DD; fi'
        )
        code, out = sh(script, timeout=30.0)
        try:
            if code == 0 and '__HEX_ERR__:MISSING' in out:
                die(f' {remote} (missing)')
            if code == 0 and '__HEX_OK__' in out:
                resp, d = read(tmp)
                if resp != 1:
                    die(f' resp={resp}')
                d = d[rem:rem + length]
            elif remote.startswith('/dev/'):
                die(f' {remote} (sh exit={code})')
            else:
                resp, d = read(remote)
                if resp != 1:
                    die(f' resp={resp}')
                d = d[offset:offset + length]
        finally:
            _rm_jiritsu_tmp(tmp)
    else:
        resp, d = read(remote)
        if resp != 1:
            die(f' resp={resp}')
        d = d[offset:offset + length]
    for i in range(0, len(d), 16):
        chunk = d[i:i + 16]
        hexs = ' '.join(f'{b:02x}' for b in chunk)
        text = ''.join(chr(b) if 32 <= b < 127 else '.' for b in chunk)
        print(f'{offset+i:08x}  {hexs:<47}  {text}')


def cmd_pull(remote_dir, local_dir):
    """tar """
    os.makedirs(local_dir, exist_ok=True)
    tgz = f'{STAGE}/pull.tgz'
    _sh(f'mkdir -p {STAGE}', quiet=True)
    print(f' {remote_dir} ...')
    code, out = sh(f'cd {remote_dir} && tar czf {tgz} . 2>&1; echo RC=$?', timeout=180)
    if 'RC=0' not in out:
        die(f': {out[-200:]}')
    resp, d = read(tgz)
    if resp != 1:
        die('')
    p = os.path.join(local_dir, '_pull.tgz')
    open(p, 'wb').write(d)
    import tarfile
    with tarfile.open(p, 'r:gz') as t:
        try:
            t.extractall(local_dir, filter='data')
        except TypeError:            # Python < 3.12  filter 
            t.extractall(local_dir)
    print(f' {local_dir}  ({len(d)}B)')
    _sh(f'rm -f {tgz}', quiet=True)


def cmd_push(local_dir, remote_dir):
    """"""
    import tarfile
    tgz = os.path.join(DATA_ROOT, '_push.tgz')
    with tarfile.open(tgz, 'w:gz') as t:
        t.add(local_dir, arcname='.')
    blob = open(tgz, 'rb').read()
    _sh(f'mkdir -p {STAGE} {remote_dir}', quiet=True)
    remote_tgz = f'{STAGE}/push.tgz'
    resp, _ = write(remote_tgz, blob)
    if resp != 1:
        die('')
    code, out = sh(f'cd {remote_dir} && tar xzf {remote_tgz} 2>&1; echo RC=$?', timeout=120)
    os.remove(tgz)
    print(f' {remote_dir}: {out.strip()[-60:]}')


def cmd_run(local_bin, args):
    """ ARM """
    if not os.path.exists(local_bin):
        die(f': {local_bin}')
    blob = open(local_bin, 'rb').read()
    _sh(f'mkdir -p {STAGE}', quiet=True)
    remote = f'{STAGE}/tool'
    resp, _ = write(remote, blob)
    if resp != 1:
        die('')
    argline = ' '.join(args)
    code, out = sh(f'chmod +x {remote} && {remote} {argline}', timeout=60)
    sys.stdout.write(out)
    print(f'[exit={code}]')


# ----------------  ----------------

def _parse_hex(s):
    s = s.replace(' ', '').replace('0x', '')
    return bytes.fromhex(s) if s else b''


def _proto_dump(tag, req, resp, out, save=False):
    """"""
    if not save:
        return
    d = os.path.join(EVIDENCE_DIR, 'proto')
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, f'{time.strftime("%Y%m%d_%H%M%S")}_{tag}.bin')
    with open(p, 'wb') as f:
        f.write(b'REQ ' + req + b'\nRESP ' + str(resp).encode() + b'\nDATA ' + out)
    print(f'  saved -> {p}')


def _show_hex(name, data, full=False):
    n = len(data) if full else min(len(data), 64)
    tail = '' if full or len(data) <= n else ' '
    print(f'  {name}({len(data)}B)={data[:n].hex()}{tail}')


def cmd_raw(pfunc, hexdata, save=False, full=False):
    """ Senser : cam.py raw 0x40 0110004010 [--save] [--full]"""
    pfunc = _int(pfunc)
    data = _parse_hex(hexdata)
    resp, out = C().pkt(pfunc, data)
    print(f'pFunc=0x{pfunc:04x}  {len(data)}B')
    print(f'  resp={resp}')
    _show_hex('out', out, full)
    _proto_dump(f'raw_{pfunc:04x}', data, resp, out, save)


def cmd_cmd(block, code, hexdata='', save=False, full=False):
    """ AdjustControl : cam.py cmd 0x603 0x1 [hex] [--save] [--full]"""
    block, code = _int(block), _int(code)
    data = _parse_hex(hexdata)
    payload = struct.pack('<HH', block, code) + data
    resp, out = C().pkt(0x40, payload)
    print(f'AdjustControl block=0x{block:04x} code=0x{code:04x} data={len(data)}B')
    print(f'  resp={resp}')
    _show_hex('out', out, full)
    _proto_dump(f'ac_{block:04x}_{code:04x}', payload, resp, out, save)


def cmd_jir(code, hexdata='', save=False, full=False):
    """ Jiritsu : cam.py jir 0x4002 [hex] [--save] [--full]"""
    code = _int(code)
    data = _parse_hex(hexdata)
    payload = struct.pack('<HH', 0x1001, code) + data
    st, out = C().jiritsu(code, data)
    print(f'Jiritsu cmd=0x{code:04x} data={len(data)}B')
    print(f'  status={("0x%08x" % st) if isinstance(st, int) else st}')
    _show_hex('out', out, full)
    _proto_dump(f'jir_{code:04x}', payload, st if isinstance(st, int) else 0, out, save)


# ----------------  ----------------

def cmd_log(pull=False):
    _sh('ls -l /log')
    if pull:
        outdir = os.path.join(EVIDENCE_DIR, 'log')
        os.makedirs(outdir, exist_ok=True)
        for name in ('AccessLog.dat', 'ThreadMonitor.bin'):
            resp, d = read(f'/log/{name}')
            if resp == 1:
                open(os.path.join(outdir, name), 'wb').write(d)
                print(f'   /log/{name}  {len(d)}B')
            else:
                print(f'  /log/{name}  resp={resp}')


SNAP_CMDS = [
    ('version', 'cat /version.txt'),
    ('uname', 'uname -a'),
    ('mounts', 'cat /proc/mounts'),
    ('partitions', 'cat /proc/partitions'),
    ('meminfo', 'cat /proc/meminfo'),
    ('ps', 'ps'),
    ('ls_tmp_jiritsu', 'ls -l /tmp/jiritsu'),
    ('ls_log', 'ls -l /log'),
    ('ls_setting', 'ls -l /setting'),
    ('ls_system', 'ls -l /system'),
    ('ls_usr_bin', 'ls -l /usr/bin'),
    ('modules', 'lsmod'),
]


def _parse_snapshot_batch(text, nonce):
    results = []
    pos = 0
    for name, cmd in SNAP_CMDS:
        b_mark = f'__SNAP_B_{nonce}_{name}__'
        e_mark = f'__SNAP_E_{nonce}_{name}__:'
        b_idx = text.find(b_mark, pos)
        if b_idx < 0:
            return None
        after_b = b_idx + len(b_mark)
        if text[after_b:after_b + 2] == '\r\n':
            body_start = after_b + 2
        elif text[after_b:after_b + 1] == '\n':
            body_start = after_b + 1
        else:
            return None
        e_idx = text.find(e_mark, body_start)
        if e_idx < 0:
            return None
        tail_start = e_idx + len(e_mark)
        nl_idx = text.find('\n', tail_start)
        if nl_idx < 0:
            code_str = text[tail_start:].strip()
            next_pos = len(text)
        else:
            code_str = text[tail_start:nl_idx].strip()
            next_pos = nl_idx + 1
        if not code_str:
            return None
        try:
            code = int(code_str)
        except ValueError:
            return None
        results.append((name, cmd, code, text[body_start:e_idx]))
        pos = next_pos
    return results


def cmd_snapshot():
    """/"""
    stamp = time.strftime('%Y%m%d_%H%M%S')
    outdir = os.path.join(EVIDENCE_DIR, 'snapshots', stamp)
    os.makedirs(outdir, exist_ok=True)
    print(f' -> {outdir}')
    nonce = os.urandom(6).hex()
    lines = []
    for name, cmd in SNAP_CMDS:
        lines.append(f'echo __SNAP_B_{nonce}_{name}__')
        lines.append(f'( {cmd} )')
        lines.append(f'echo __SNAP_E_{nonce}_{name}__:$?')
    b_code, b_out = sh('\n'.join(lines), timeout=60.0)
    parsed = _parse_snapshot_batch(b_out, nonce) if (b_code >= 0 and b_out) else None
    if parsed is None:
        parsed = []
        for name, cmd in SNAP_CMDS:
            code, out = sh(cmd, timeout=40)
            parsed.append((name, cmd, code, out))
    for name, cmd, code, out in parsed:
        with open(os.path.join(outdir, f'{name}.txt'), 'w', encoding='utf-8') as f:
            f.write(f'# {cmd}  (exit={code})\n')
            f.write(out)
        print(f'  {name:16s} {len(out):6d}B  exit={code}')
    print('')


def cmd_watch(cmdstr, interval=2.0, times=10):
    """"""
    for i in range(times):
        code, out = sh(cmdstr)
        print(f'--- [{i+1}/{times}] exit={code} ---')
        sys.stdout.write(out)
        if i + 1 < times:
            time.sleep(interval)


# ----------------  ----------------

def cmd_shell():
    """ shell"""
    C()
    ensure_mount()
    print(' shellexit  Ctrl-D ')
    n = 0
    while True:
        try:
            line = input('cam> ')
        except (EOFError, KeyboardInterrupt):
            print()
            break
        line = line.strip()
        if not line:
            continue
        if line in ('exit', 'quit'):
            break
        n += 1
        code, out = sh(line, timeout=180)
        sys.stdout.write(out)
        if out and not out.endswith('\n'):
            sys.stdout.write('\n')
        print(f'[exit={code}]')
    print(f'{n} ')


def cmd_spawn(cmdstr, log='/log/camtool/spawn.log'):
    """ PID

    
      1.  setsid / nohup `command -v`sh 
      2. while/for/ if-then 
          daemon.sh `sh daemon.sh &`
    """
    ensure_mount()
    daemon = f'{REMOTE_DIR}/daemon.sh'
    resp, _ = write(daemon, ('#!/bin/sh\n' + cmdstr + '\n').encode())
    if resp != 1:
        die(f' daemon.sh  resp={resp}')
    script = (
        'mkdir -p /log/camtool\n'
        f'LOG={log}\n'
        f'sh {daemon} >$LOG 2>&1 </dev/null &\n'
        'echo SPAWN_PID=$!\n'
    )
    code, out = sh(script, timeout=40)
    sys.stdout.write(out)
    print(f': {log} cam.py tail {log} ')


def cmd_kill(target, confirm=False, sig=9):
    """cam.py kill <pid|> [--confirm]"""
    if target.isdigit():
        _sh(f'kill -{sig} {target} && echo killed')
        return
    if not confirm:
        print(f': killall -{sig} {target} --confirm ')
        return
    _sh(f'killall -{sig} {target} && echo killed')


def cmd_reboot(action='reboot', confirm=False):
    """/cam.py reboot [reboot|poweroff] --confirm"""
    if not confirm:
        print(f': sync; {action} --confirm ')
        return
    print(f' sync; {action} USB ')
    try:
        sh(f'sync; {action}', timeout=10)
    except Exception:
        pass


# ----------------  ----------------

def cmd_diff(remote_a, remote_b):
    """/"""
    a = read_or_die(remote_a)
    b = read_or_die(remote_b)
    print(f'A {remote_a}  {len(a)}B  md5={md5(a)}')
    print(f'B {remote_b}  {len(b)}B  md5={md5(b)}')
    full_diff, _ = _count_and_sample_diffs(a, b, max_samples=0)
    if full_diff == 0:
        print('')
        return
    if len(a) != len(b):
        print(f': {len(a)} vs {len(b)}')
    n = min(len(a), len(b))
    mva = memoryview(a)[:n]
    mvb = memoryview(b)[:n]
    total, _ = _count_and_sample_diffs(mva, mvb, max_samples=32)
    if total == 0:
        print(' 0B 0 ')
        return
    ranges = []
    num_ranges = 0
    start = None
    for base in range(0, n, 65536):
        end_outer = min(base + 65536, n)
        if mva[base:end_outer].tobytes() == mvb[base:end_outer].tobytes():
            if start is not None:
                if len(ranges) < 20:
                    ranges.append((start, base - 1))
                num_ranges += 1
                start = None
            continue
        for sub in range(base, end_outer, 1024):
            end_sub = min(sub + 1024, end_outer)
            sa = mva[sub:end_sub].tobytes()
            sb = mvb[sub:end_sub].tobytes()
            if sa == sb:
                if start is not None:
                    if len(ranges) < 20:
                        ranges.append((start, sub - 1))
                    num_ranges += 1
                    start = None
                continue
            for i, (ba, bb) in enumerate(zip(sa, sb), sub):
                if ba != bb:
                    if start is None:
                        start = i
                elif start is not None:
                    if len(ranges) < 20:
                        ranges.append((start, i - 1))
                    num_ranges += 1
                    start = None
    if start is not None:
        if len(ranges) < 20:
            ranges.append((start, n - 1))
        num_ranges += 1
    print(f' {total}B {num_ranges} ')
    for s, e in ranges[:20]:
        print(f'  0x{s:08x}..0x{e:08x} ({e-s+1}B)')
    if num_ranges > 20:
        print(f'    {num_ranges-20} ')
    s = ranges[0][0]
    lo = max(0, s - 16)
    hi = min(n, s + 48)
    print(f'\n 0x{lo:x}:')
    for i in range(lo, hi, 16):
        aa = a[i:i+16]
        bb = b[i:i+16]
        mark = ' ' if aa == bb else '*'
        print(f'{mark} {i:08x}  {aa.hex():<32}  {bb.hex()}')


def cmd_tail(remote, nbytes=4096):
    """ 500MB  /log dd """
    nbytes = _int(nbytes)
    if nbytes <= 0:
        return
    tmp = f'{REMOTE_DIR}/_tail.bin'
    qremote = shlex.quote(remote)
    max_NonSeek_Blocks = max(64, (nbytes + 4095) // 4096)
    script = (
        f'rm -f {tmp}; '
        f'if [ ! -e {qremote} ]; then echo __TAIL_ERR__:MISSING; '
        f'else '
        f'sz=$(wc -c < {qremote} 2>/dev/null); set -- $sz; sz=${{1:-0}}; '
        f'case "$sz" in ""|*[!0-9]*) sz=0 ;; esac; '
        f'if [ "$sz" -eq 0 ]; then '
        f'(busybox tail -c {nbytes} {qremote} > {tmp} 2>/dev/null '
        f'|| busybox dd if={qremote} of={tmp} bs=4096 count={max_NonSeek_Blocks} 2>/dev/null '
        f'|| : > {tmp}); '
        f'echo "__TAIL_OK__:$sz"; '
        f'elif [ "$sz" -le {nbytes} ]; then '
        f'cat {qremote} > {tmp} 2>/dev/null; '
        f'echo "__TAIL_OK__:$sz"; '
        f'else '
        f'off=$((sz - {nbytes})); skip=$((off / 512)); '
        f'cnt=$(( (sz - skip * 512 + 511) / 512 + 2 )); '
        f'if busybox dd if={qremote} of={tmp} bs=512 skip=$skip count=$cnt 2>/dev/null && [ -s {tmp} ]; then '
        f'echo "__TAIL_OK__:$sz"; '
        f'elif busybox tail -c {nbytes} {qremote} > {tmp} 2>/dev/null && [ -s {tmp} ]; then '
        f'echo "__TAIL_OK__:$sz"; '
        f'else '
        f'busybox dd if={qremote} of={tmp} bs=4096 count={max_NonSeek_Blocks} 2>/dev/null; '
        f'echo "__TAIL_OK__:$sz"; '
        f'fi; fi; fi'
    )
    code, out = sh(script, timeout=30.0)
    try:
        if code == 0 and '__TAIL_ERR__:MISSING' in out:
            die(f' {remote} (missing)')
        if code == 0 and '__TAIL_OK__:' in out and remote != tmp:
            resp, d = read(tmp)
            if resp != 1:
                die(f' resp={resp}')
            d = d[-nbytes:]
        elif remote.startswith('/dev/'):
            die(f' {remote} (sh exit={code})')
        else:
            resp, d = read(remote)
            if resp != 1:
                die(f' resp={resp}')
            d = d[-nbytes:]
    finally:
        if remote != tmp:
            _rm_jiritsu_tmp(tmp)
    sys.stdout.write(d.decode('latin1'))
    if d and not d.endswith(b'\n'):
        print()


def cmd_grep(pattern, remote, ignore_case=False):
    """"""
    flag = '-i ' if ignore_case else ''
    _sh(f"grep -n {flag}'{pattern}' {remote}")


def cmd_lsr(root='/', pattern=None, limit=2000):
    """busybox  find ls -lR """
    clean_root = (root or '/').rstrip('/') or '/'
    exclude_virtual = (clean_root == '/')
    if exclude_virtual:
        script = (
            'echo "/:"; ls -l / 2>/dev/null; '
            'for e in /*; do '
            '[ "$e" = "/proc" ] || [ "$e" = "/sys" ] || [ ! -e "$e" ] && continue; '
            'if [ -d "$e" ] && [ ! -L "$e" ]; then echo ""; ls -lR "$e" 2>/dev/null; fi; '
            'done'
        )
        code, out = sh(script, timeout=120)
    else:
        code, out = sh(f'ls -lR {shlex.quote(clean_root)}', timeout=120)
    cur = ''
    hits = []
    for line in out.splitlines():
        if line.startswith('/') and line.endswith(':'):
            cur = line[:-1]
            continue
        p = line.split()
        if len(p) >= 8 and p[0][:1] in ('-', 'd', 'l', 'c', 'b'):
            name = p[-1]
            if exclude_virtual:
                if cur in ('', '/') and name in ('proc', 'sys'):
                    continue
                if cur in ('/proc', '/sys') or cur.startswith('/proc/') or cur.startswith('/sys/'):
                    continue
            if pattern and pattern.lower() not in name.lower():
                continue
            full_path = f'/{name}' if cur == '/' else (f'{cur}/{name}' if cur else name)
            hits.append((p[0], p[4], full_path))
    for mode, size, path in hits[:limit]:
        print(f'{mode:11s} {size:>10s}  {path}')
    print(f' {len(hits)} ' + ('' if len(hits) <= limit else f' {limit}'))


def cmd_md5(remote):
    """ md5 md5sum """
    caps = _load_state().get('caps') or {}
    if caps.get('md5sum', True):
        code, out = sh(f'md5sum {remote}')
        if code == 0 and 'not found' not in out and out.strip():
            print(out.strip())
            return
    resp, d = read(remote)
    if resp != 1:
        die(f' resp={resp}')
    print(f'{md5(d)}  {remote}  ({len(d)}B, )')


def cmd_sysfs(path, value=None, confirm=False):
    """/ sysfs --confirm/sys/power/image_drop"""
    if value is None:
        _sh(f'cat {path}')
        return
    if not confirm:
        print(f': echo {value} > {path}')
        print(' --confirm sysfs ')
        return
    _sh(f'echo {value} > {path} && cat {path}')


def cmd_irq(pattern=None):
    """ liro/dma330 """
    code, out = sh('cat /proc/interrupts')
    lines = out.splitlines()
    if pattern:
        head = lines[:1]
        body = [l for l in lines[1:] if pattern.lower() in l.lower()]
        lines = head + body
    print('\n'.join(lines))


def cmd_pf():
    """ pFunc  Jiritsu """
    print('pFunc:')
    for f, n, d in [(0x40, 'AdjustControl', 'Senser block+code'),
                    (0xff01, 'FileControl', '//'),
                    (0xff03, 'MemoryDump', ' base/size ')]:
        print(f'  0x{f:04x}  {n:16s} {d}')
    print('\nJiritsu (block=0x1001):')
    for c, n in [(0x4001, 'MODE'), (0x4002, 'MOUNT'), (0x4003, 'FORMAT ()'),
                 (0x4004, 'START'), (0x4005, 'DEBUG'), (0x4006, 'FIRMUP ()'),
                 (0x400d, 'GET_VERSION'), (0x400f, 'SET_FILE_PATH'),
                 (0x4010, 'SET_FILE2'), (0x4011, 'GET_FILE2')]:
        print(f'  0x{c:04x}  {n}')


def cmd_snapdiff(a=None, b=None):
    """"""
    base = os.path.join(EVIDENCE_DIR, 'snapshots')
    if not os.path.isdir(base):
        die(' cam.py snapshot')
    dirs = sorted(d for d in os.listdir(base) if os.path.isdir(os.path.join(base, d)))
    if not a:
        if len(dirs) < 2:
            die('')
        a, b = dirs[-2], dirs[-1]
    b = b or dirs[-1]
    pa, pb = os.path.join(base, a), os.path.join(base, b)
    import difflib
    names = sorted(set(os.listdir(pa)) | set(os.listdir(pb)))
    changed = 0
    for n in names:
        fa, fb = os.path.join(pa, n), os.path.join(pb, n)
        ta = (open(fa, encoding='utf-8', errors='replace').read().splitlines()
              if os.path.exists(fa) else [])
        tb = (open(fb, encoding='utf-8', errors='replace').read().splitlines()
              if os.path.exists(fb) else [])
        if ta == tb:
            continue
        changed += 1
        print(f'\n=== {n} ===')
        diff = list(difflib.unified_diff(ta, tb, fromfile=a, tofile=b, lineterm='', n=2))
        for line in diff[:80]:
            print(line)
        if len(diff) > 80:
            print(f'  {len(diff)-80} ')
    print(f'\n{changed}/{len(names)}   ({a} -> {b})')


# ----------------  ----------------

USAGE = __doc__


def main():
    if len(sys.argv) < 2:
        print(USAGE)
        return 0
    cmd = sys.argv[1]
    args = sys.argv[2:]

    if cmd in ('-h', '--help', 'help'):
        print(USAGE)
        return 0

    # ---  ---
    if cmd == 'info':
        cmd_info()
    elif cmd == 'doctor':
        return cmd_doctor()
    elif cmd == 'parts':
        cmd_parts('--probe' in args)
    elif cmd == 'backup':
        devs = [a for a in args if not a.startswith('--')]
        cmd_backup(devs, '--all' in args)
    elif cmd == 'restore':
        if not args:
            die(': cam.py restore <dev> [--confirm] [--force]')
        dev = [a for a in args if not a.startswith('--')][0]
        cmd_restore(dev, '--confirm' in args, '--force' in args)
    elif cmd == 'verify':
        return 1 if cmd_verify([a for a in args if not a.startswith('--')]) else 0

    # ---  ---
    elif cmd == 'cat':
        if not args:
            die(': cam.py cat <remote>')
        cmd_cat(args[0])
    elif cmd == 'get':
        if not args:
            die(': cam.py get <remote> [local]')
        cmd_get(args[0], args[1] if len(args) > 1 else None)
    elif cmd == 'put':
        if len(args) < 2:
            die(': cam.py put <local> <remote>')
        cmd_put(args[0], args[1])
    elif cmd == 'rm':
        if not args:
            die(': cam.py rm <remote>')
        cmd_rm(args[0])
    elif cmd == 'hex':
        if not args:
            die(': cam.py hex <remote> [offset] [length]')
        cmd_hex(args[0],
                args[1] if len(args) > 1 else 0,
                args[2] if len(args) > 2 else 256)
    elif cmd == 'slice':
        if len(args) < 3:
            die(': cam.py slice <dev> <offset> <length> [local]')
        cmd_slice(args[0], args[1], args[2], args[3] if len(args) > 3 else None)
    elif cmd == 'pull':
        if len(args) < 2:
            die(': cam.py pull <remote_dir> <local_dir>')
        cmd_pull(args[0], args[1])
    elif cmd == 'push':
        if len(args) < 2:
            die(': cam.py push <local_dir> <remote_dir>')
        cmd_push(args[0], args[1])

    # ---  ---
    elif cmd == 'sh':
        return cmd_sh(args)
    elif cmd == 'shf':
        if not args:
            die(': cam.py shf <local_script>')
        return cmd_shf(args[0])
    elif cmd == 'run':
        if not args:
            die(': cam.py run <local_bin> [args...]')
        cmd_run(args[0], args[1:])
    elif cmd == 'shell':
        cmd_shell()
    elif cmd == 'spawn':
        if not args:
            die(': cam.py spawn "<>" []')
        cmd_spawn(args[0], args[1] if len(args) > 1 else '/log/camtool/spawn.log')
    elif cmd == 'kill':
        if not args:
            die(': cam.py kill <pid|> [--confirm]')
        rest = [a for a in args if not a.startswith('--')]
        cmd_kill(rest[0], '--confirm' in args)
    elif cmd == 'reboot':
        rest = [a for a in args if not a.startswith('--')]
        cmd_reboot(rest[0] if rest else 'reboot', '--confirm' in args)
    elif cmd == 'watch':
        if not args:
            die(': cam.py watch "<>" [] []')
        cmd_watch(args[0],
                  float(args[1]) if len(args) > 1 else 2.0,
                  int(args[2]) if len(args) > 2 else 10)

    # ---  ---
    elif cmd == 'ls':
        cmd_ls(args)
    elif cmd == 'lsr':
        rest = [a for a in args if not a.startswith('-')]
        cmd_lsr(rest[0] if rest else '/', rest[1] if len(rest) > 1 else None)
    elif cmd == 'stat':
        if not args:
            die(': cam.py stat <path>')
        cmd_stat(args[0])
    elif cmd == 'df':
        cmd_df()
    elif cmd == 'ps':
        cmd_ps()
    elif cmd == 'mem':
        cmd_mem()
    elif cmd == 'dmesg':
        rest = [a for a in args if not a.startswith('-')]
        n = int(rest[0]) if rest and rest[0].isdigit() else 60
        pat = rest[1] if len(rest) > 1 else None
        cmd_dmesg(n, pat)
    elif cmd == 'irq':
        cmd_irq(args[0] if args else None)
    elif cmd == 'log':
        cmd_log('--pull' in args)
    elif cmd == 'snapshot':
        cmd_snapshot()
    elif cmd == 'snapdiff':
        rest = [a for a in args if not a.startswith('-')]
        cmd_snapdiff(rest[0] if rest else None, rest[1] if len(rest) > 1 else None)

    # ---  ---
    elif cmd == 'diff':
        if len(args) < 2:
            die(': cam.py diff <remoteA> <remoteB>')
        cmd_diff(args[0], args[1])
    elif cmd == 'tail':
        if not args:
            die(': cam.py tail <remote> []')
        cmd_tail(args[0], args[1] if len(args) > 1 else 4096)
    elif cmd == 'grep':
        if len(args) < 2:
            die(': cam.py grep <> <remote> [-i]')
        rest = [a for a in args if a != '-i']
        cmd_grep(rest[0], rest[1], '-i' in args)
    elif cmd == 'md5':
        if not args:
            die(': cam.py md5 <remote>')
        cmd_md5(args[0])

    # ---  ---
    elif cmd == 'caps':
        cmd_caps('--refresh' in args)
    elif cmd == 'dev':
        cmd_dev(args[0] if args else None)
    elif cmd == 'modinfo':
        if not args:
            die(': cam.py modinfo <>  : cam.py modinfo liro')
        cmd_modinfo(args[0])
    elif cmd == 'sysfs':
        if not args:
            die(': cam.py sysfs <> [] [--confirm]')
        rest = [a for a in args if a != '--confirm']
        cmd_sysfs(rest[0], rest[1] if len(rest) > 1 else None, '--confirm' in args)
    elif cmd == 'setting':
        cmd_setting(args)

    # ---  ---
    elif cmd == 'mount':
        cmd_mount(args)
    elif cmd == 'umount':
        if not args:
            die(': cam.py umount <>')
        cmd_umount(args[0])
    elif cmd == 'sd':
        cmd_sd()

    # ---  ---
    elif cmd == 'raw':
        rest = [a for a in args if not a.startswith('--')]
        if not rest:
            die(': cam.py raw <pfunc> [hexdata] [--save] [--full]')
        cmd_raw(rest[0], rest[1] if len(rest) > 1 else '',
                '--save' in args, '--full' in args)
    elif cmd == 'cmd':
        rest = [a for a in args if not a.startswith('--')]
        if len(rest) < 2:
            die(': cam.py cmd <block> <code> [hexdata] [--save] [--full]')
        cmd_cmd(rest[0], rest[1], rest[2] if len(rest) > 2 else '',
                '--save' in args, '--full' in args)
    elif cmd == 'jir':
        rest = [a for a in args if not a.startswith('--')]
        if not rest:
            die(': cam.py jir <code> [hexdata] [--save] [--full]')
        cmd_jir(rest[0], rest[1] if len(rest) > 1 else '',
                '--save' in args, '--full' in args)
    elif cmd == 'pf':
        cmd_pf()

    # ---  ---
    elif cmd == 'reset':
        cmd_reset()
    elif cmd == 'wait':
        return cmd_wait(int(args[0]) if args else 120)

    else:
        die(f': {cmd}\n\n{USAGE}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
