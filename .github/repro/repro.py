#!/usr/bin/env python3
# Boot qemu-intel64:citest_smp repeatedly, run ostest like NTFC does, and keep
# the serial log plus a gdb / QEMU monitor dump whenever it crashes or hangs.
import os, re, subprocess, sys, threading, time

elf, out, iters, tmo = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
maxfail = int(os.environ.get('MAXFAIL', '5'))
os.makedirs(out, exist_ok=True)
CRASH = re.compile(rb'dump_assert_info|_assert: |Assertion failed|PANIC|up_dump_register|Unhandled exception|General Protection|Page Fault')
DONE = re.compile(rb'ostest_main: Exiting with status (-?\d+)')
summ = open(os.path.join(out, 'summary.txt'), 'a', buffering=1)
fails = 0

def gdb_dump(port, path):
    gdb = next((g for g in ('gdb-multiarch', 'gdb') if subprocess.call(['sh', '-c', f'command -v {g}'], stdout=subprocess.DEVNULL) == 0), None)
    if not gdb:
        open(path, 'w').write('no gdb in image\n'); return
    cmd = [gdb, '-nx', '-batch', '-ex', 'set pagination off', '-ex', 'set architecture i386:x86-64',
           '-ex', f'target remote 127.0.0.1:{port}', '-ex', 'info threads', '-ex', 'thread apply all bt 30',
           '-ex', 'thread apply all info registers rip rsp rbp rflags', elf]
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
        open(path, 'wb').write(r.stdout)
    except subprocess.TimeoutExpired:
        open(path, 'w').write('gdb timed out\n')

for i in range(1, iters + 1):
    port = 20000 + (os.getpid() % 1000) * 10 + (i % 10)
    log = os.path.join(out, f'serial-{i}.log')
    p = subprocess.Popen(['qemu-system-x86_64', '-m', '2G', '-smp', os.environ.get('QEMU_SMP', '4'), '-cpu', 'max', '-nographic',
                          '-serial', 'mon:stdio', '-kernel', elf, '-gdb', f'tcp:127.0.0.1:{port}'],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    buf = bytearray(); lock = threading.Lock()
    def reader():
        with open(log, 'wb') as f:
            for chunk in iter(lambda: os.read(p.stdout.fileno(), 4096), b''):
                f.write(chunk); f.flush()
                with lock: buf.extend(chunk)
    t = threading.Thread(target=reader, daemon=True); t.start()
    def wait(pat, secs):
        end = time.time() + secs
        while time.time() < end and p.poll() is None:
            with lock:
                if CRASH.search(buf): return 'crash'
                m = pat.search(buf)
                if m: return m
            time.sleep(0.2)
        return 'exited' if p.poll() is not None else 'timeout'
    def send(s):
        p.stdin.write(s.encode()); p.stdin.flush()
    start = time.time()
    r = wait(re.compile(rb'nsh> '), 90)
    if not isinstance(r, re.Match):
        res = 'boot-' + r
    else:
        send('setlogmask e\n'); time.sleep(0.5); send('ostest\n')
        r = wait(DONE, tmo)
        res = f'pass status={r.group(1).decode()}' if isinstance(r, re.Match) else r
        if isinstance(r, re.Match) and r.group(1) != b'0': res = 'fail ' + res
    dur = int(time.time() - start)
    bad = not res.startswith('pass')
    if bad and p.poll() is None:
        time.sleep(3)                                  # let the assert dump finish
        gdb_dump(port, os.path.join(out, f'gdb-{i}.txt'))
        try:                                           # QEMU monitor: Ctrl-A c
            send('\x01c'); time.sleep(1); send('info registers -a\n'); time.sleep(2); send('info cpus\n'); time.sleep(1)
        except Exception: pass
    p.kill(); p.wait(); t.join(5)
    if not bad: os.remove(log)
    else: fails += 1
    summ.write(f'iter={i} result={res} dur={dur}s\n')
    print(f'iter={i} result={res} dur={dur}s', flush=True)
    if fails >= maxfail: break
summ.write(f'RESULT iters={i} fails={fails}\n')
