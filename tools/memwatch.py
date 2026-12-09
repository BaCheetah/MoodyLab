r"""memwatch.py - log the game's memory over a session (Python stdlib only, Windows).

Samples KingdomCome.exe every N seconds into a CSV: process commit (private bytes,
what kcd.log's crash footer calls "PageFile usage"), working set, handles, and the
system's RAM and commit. New kcd.log lines are scanned between samples, so the CSV
also marks save loads, saves, Lua panics and the quit. Waits for the game if it is
not running yet and stops when it exits (--keep: wait for the next start).

  python -I tools/memwatch.py [-i 30] [-o file.csv] [--game <KCD2 folder>] [--keep]

Output default: notes/memwatch/<start time>.csv (git-ignored). Read-only: the tool
only queries the process and reads kcd.log, it never touches the game.
"""
import argparse, csv, ctypes, os, sys, time
from ctypes import wintypes as wt

EXE = 'kingdomcome.exe'
MB = 1024 * 1024

k32 = ctypes.WinDLL('kernel32', use_last_error=True)
k32.OpenProcess.restype = wt.HANDLE
k32.CreateToolhelp32Snapshot.restype = wt.HANDLE


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [('dwSize', wt.DWORD), ('cntUsage', wt.DWORD), ('th32ProcessID', wt.DWORD),
                ('th32DefaultHeapID', ctypes.c_size_t), ('th32ModuleID', wt.DWORD), ('cntThreads', wt.DWORD),
                ('th32ParentProcessID', wt.DWORD), ('pcPriClassBase', ctypes.c_long), ('dwFlags', wt.DWORD),
                ('szExeFile', wt.WCHAR * 260)]


class PMC_EX(ctypes.Structure):
    _fields_ = [('cb', wt.DWORD), ('PageFaultCount', wt.DWORD)] + [
        (n, ctypes.c_size_t) for n in ('PeakWorkingSetSize', 'WorkingSetSize', 'QuotaPeakPagedPoolUsage',
                                       'QuotaPagedPoolUsage', 'QuotaPeakNonPagedPoolUsage',
                                       'QuotaNonPagedPoolUsage', 'PagefileUsage', 'PeakPagefileUsage',
                                       'PrivateUsage')]


class PERF_INFO(ctypes.Structure):
    _fields_ = [('cb', wt.DWORD)] + [
        (n, ctypes.c_size_t) for n in ('CommitTotal', 'CommitLimit', 'CommitPeak', 'PhysicalTotal',
                                       'PhysicalAvailable', 'SystemCache', 'KernelTotal', 'KernelPaged',
                                       'KernelNonpaged', 'PageSize')] + [
        ('HandleCount', wt.DWORD), ('ProcessCount', wt.DWORD), ('ThreadCount', wt.DWORD)]


def find_pid():
    snap = k32.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if snap in (None, wt.HANDLE(-1).value):
        return None
    try:
        e = PROCESSENTRY32W(dwSize=ctypes.sizeof(PROCESSENTRY32W))
        ok = k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            if e.szExeFile.lower() == EXE:
                return e.th32ProcessID
            ok = k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        k32.CloseHandle(snap)
    return None


class Proc:
    def __init__(self, pid):
        self.pid = pid
        self.h = k32.OpenProcess(0x1000 | 0x0010, False, pid)  # QUERY_LIMITED_INFORMATION | VM_READ
        if not self.h:
            raise OSError(ctypes.get_last_error(), 'OpenProcess failed for pid %d' % pid)
        buf = ctypes.create_unicode_buffer(1024)
        n = wt.DWORD(len(buf))
        self.path = buf.value if k32.QueryFullProcessImageNameW(self.h, 0, buf, ctypes.byref(n)) else ''
        c, x, kk, u = (wt.FILETIME() for _ in range(4))
        k32.GetProcessTimes(self.h, ctypes.byref(c), ctypes.byref(x), ctypes.byref(kk), ctypes.byref(u))
        ft = (c.dwHighDateTime << 32) | c.dwLowDateTime
        self.started = ft / 1e7 - 11644473600  # FILETIME -> Unix time

    def alive(self):
        code = wt.DWORD()
        return bool(k32.GetExitCodeProcess(self.h, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE

    def memory(self):
        m = PMC_EX(cb=ctypes.sizeof(PMC_EX))
        if not k32.K32GetProcessMemoryInfo(self.h, ctypes.byref(m), m.cb):
            return None
        handles = wt.DWORD()
        k32.GetProcessHandleCount(self.h, ctypes.byref(handles))
        return m, handles.value

    def close(self):
        k32.CloseHandle(self.h)


def system():
    p = PERF_INFO(cb=ctypes.sizeof(PERF_INFO))
    k32.K32GetPerformanceInfo(ctypes.byref(p), p.cb)
    pg = p.PageSize / MB
    return dict(sys_ram_used_pct=round(100 * (1 - p.PhysicalAvailable / p.PhysicalTotal)),
                sys_avail_mb=round(p.PhysicalAvailable * pg), sys_commit_mb=round(p.CommitTotal * pg),
                sys_commit_limit_mb=round(p.CommitLimit * pg))


# kcd.log line markers -> event tags (first match wins per line)
MARKS = [('PANIC', 'panic'), ('*ERROR', 'error'), ('Loading saved game', 'load'),
         ('SaveEntities:', 'save'), ('CSystem::Quit', 'quit')]


class LogTail:
    """Reads new kcd.log bytes; the game rewrites the file at every start."""

    def __init__(self, path):
        self.path, self.pos = path, None

    def events(self):
        try:
            size = os.path.getsize(self.path)
        except OSError:
            return []
        if self.pos is None or size < self.pos:
            self.pos = 0 if self.pos is not None else size  # first call: skip what is already there
            if self.pos == size:
                return []
        with open(self.path, 'rb') as f:
            f.seek(self.pos)
            data = f.read(size - self.pos)
        cut = data.rfind(b'\n') + 1  # keep a half-written last line for the next read
        self.pos += cut
        tags = []
        for line in data[:cut].decode('latin-1').splitlines():
            for key, tag in MARKS:
                if key in line:
                    tags.append(tag)
                    break
        return tags


FIELDS = ['time', 'uptime_min', 'commit_mb', 'working_set_mb', 'peak_commit_mb', 'handles',
          'sys_ram_used_pct', 'sys_avail_mb', 'sys_commit_mb', 'sys_commit_limit_mb', 'events']


def squash(tags):
    """'save,save,load' -> 'save x2,load' (keeps order of first appearance)."""
    out = {}
    for t in tags:
        out[t] = out.get(t, 0) + 1
    return ','.join(t if n == 1 else '%s x%d' % (t, n) for t, n in out.items())


def wait_for_game(poll):
    said = False
    while True:
        pid = find_pid()
        if pid:
            return pid
        if not said:
            print('waiting for KingdomCome.exe ...')
            said = True
        time.sleep(poll)


def watch(pid, args, writer, fh):
    p = Proc(pid)
    game = args.game or (os.path.dirname(os.path.dirname(os.path.dirname(p.path))) if p.path else '')
    tail = LogTail(os.path.join(game, 'kcd.log')) if game else None
    if tail:
        tail.events()  # position at the current end
    print('pid %d, started %s' % (pid, time.strftime('%H:%M:%S', time.localtime(p.started))))
    if not tail:
        print('game folder unknown: no kcd.log events (use --game)')
    first = last = load_up = None
    tags = []
    try:
        while p.alive():
            if tail:
                tags += tail.events()
            got = p.memory()
            if got:
                m, handles = got
                now = time.time()
                row = dict(time=time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now)),
                           uptime_min=round((now - p.started) / 60, 1),
                           commit_mb=round(m.PrivateUsage / MB), working_set_mb=round(m.WorkingSetSize / MB),
                           peak_commit_mb=round(m.PeakPagefileUsage / MB), handles=handles,
                           events=squash(tags), **system())
                writer.writerow(row)
                fh.flush()
                if 'load' in tags and load_up is None:
                    load_up = row['uptime_min']
                # growth is measured from 3 min after the first save load (start-up fill excluded)
                if first is None and load_up is not None and row['uptime_min'] >= load_up + 3:
                    first = row
                last = row
                print('%s up %5.1fm commit %6d MB ws %6d MB ram %3d%% %s' % (
                    row['time'][11:], row['uptime_min'], row['commit_mb'], row['working_set_mb'],
                    row['sys_ram_used_pct'], row['events'])[:79])
                tags = []
            for _ in range(int(args.interval * 2)):
                if not p.alive():
                    break
                time.sleep(0.5)
    finally:
        if tail:
            tags += tail.events()
        if tags:
            writer.writerow(dict(time=time.strftime('%Y-%m-%d %H:%M:%S'), events=squash(tags)))
            fh.flush()
            print('after the last sample: %s' % squash(tags))
        p.close()
    print('game exited')
    if first and last and last['uptime_min'] > first['uptime_min']:
        hours = (last['uptime_min'] - first['uptime_min']) / 60
        print('after the load: commit %d -> %d MB (peak %d), %+.0f MB/h over %.1f h' % (
            first['commit_mb'], last['commit_mb'], last['peak_commit_mb'],
            (last['commit_mb'] - first['commit_mb']) / hours, hours))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('-i', '--interval', type=float, default=30, help='seconds between samples (default 30)')
    ap.add_argument('-o', '--out', help='CSV file (default notes/memwatch/<start time>.csv)')
    ap.add_argument('--game', help='KCD2 folder for kcd.log (default: from the running exe)')
    ap.add_argument('--keep', action='store_true', help='after the game exits, wait for the next start')
    args = ap.parse_args(argv)
    if os.name != 'nt':
        sys.exit('memwatch: Windows only')
    if args.interval < 5:
        sys.exit('memwatch: interval below 5 s is not useful (and polls too often)')
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    while True:
        pid = wait_for_game(5)
        out = args.out or os.path.join(repo, 'notes', 'memwatch', time.strftime('%Y-%m-%d_%H-%M-%S') + '.csv')
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        new = not os.path.exists(out) or os.path.getsize(out) == 0
        with open(out, 'a', newline='', encoding='utf-8') as fh:
            w = csv.DictWriter(fh, FIELDS)
            if new:
                w.writeheader()
            print('writing %s' % out)
            watch(pid, args, w, fh)
        if not args.keep:
            return  # with --keep and -o, later sessions append to the same file


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('\nstopped')
