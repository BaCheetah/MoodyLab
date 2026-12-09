r"""crashcatch.py - catch the game's crashes from outside and read the Lua state (stdlib, Windows).

KCD2's release build logs no Lua runtime error; a failing script only shows when the engine
dies with "PANIC: unprotected error during Lua-API call", and BugSplat's dump keeps nothing
but a few KB of stack. This tool looks into the process instead:

  python -I tools/crashcatch.py               attach as debugger, wait for a crash
  python -I tools/crashcatch.py --scan        read the live game's memory once for Lua
                                              error messages (silent mod errors linger)
  python -I tools/crashcatch.py --sample 200  suspend the main thread 200 times and show
                                              the Lua stacks found (checks the layout)

Watch mode attaches with DebugActiveProcess (the game runs on; if this tool dies, the game
keeps running: DebugSetProcessKillOnExit off; Ctrl+C detaches). On a fatal exception (engine
fatal error 0xC8, a breakpoint, 0xC00000FF, any second-chance exception) it freezes the game,
writes a report and a minidump to notes/crashcatch/, then lets the crash go on:
  - exception, registers, return addresses on the crashing thread's stack (module+offset)
  - every lua_State referenced from that stack (Lua 5.1 layout, x64): Lua heap size, error
    object, and the call chain at the error (script:line per frame, C functions as
    module+offset). At a panic the engine has already reset the CallInfo chain, so the frames
    are read from the stale CallInfo array (the deepest valid chain).
  - Lua error messages anywhere in the game's private memory ("x.lua:12: attempt to ...")
  - the last debug-output strings the game sent (OutputDebugString)
With a debugger attached the engine may break (int3) on errors instead of raising: a
breakpoint is caught the same way and then skipped, as if no debugger was there. BugSplat
does not write its own dump while a debugger is attached.

  python -I tools/crashcatch.py --guard       watch mode, plus a hardware write breakpoint on the
                                              main lua_State's `top` in every thread but Main: names
                                              each thread that runs Lua beside Main (a race)

Never writes to the game's memory; the only effects on the game are the debugger attachment and,
with --guard, the other threads' debug registers (cleared again on detach: stop with Ctrl+C or a
file notes/crashcatch/STOP, never by killing the tool).
"""
import argparse, bisect, collections, ctypes, os, re, struct, sys, time
from ctypes import wintypes as wt

EXE = 'kingdomcome.exe'
MB = 1024 * 1024
k32 = ctypes.WinDLL('kernel32', use_last_error=True)
ntdll = ctypes.WinDLL('ntdll')
dbghelp = ctypes.WinDLL('dbghelp', use_last_error=True)


class MBI(ctypes.Structure):
    _fields_ = [('BaseAddress', ctypes.c_void_p), ('AllocationBase', ctypes.c_void_p),
                ('AllocationProtect', wt.DWORD), ('PartitionId', wt.WORD), ('RegionSize', ctypes.c_size_t),
                ('State', wt.DWORD), ('Protect', wt.DWORD), ('Type', wt.DWORD)]


class MODINFO(ctypes.Structure):
    _fields_ = [('base', ctypes.c_void_p), ('size', wt.DWORD), ('entry', ctypes.c_void_p)]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [('dwSize', wt.DWORD), ('cntUsage', wt.DWORD), ('th32ProcessID', wt.DWORD),
                ('th32DefaultHeapID', ctypes.c_size_t), ('th32ModuleID', wt.DWORD), ('cntThreads', wt.DWORD),
                ('th32ParentProcessID', wt.DWORD), ('pcPriClassBase', ctypes.c_long), ('dwFlags', wt.DWORD),
                ('szExeFile', wt.WCHAR * 260)]


class THREADENTRY32(ctypes.Structure):
    _fields_ = [('dwSize', wt.DWORD), ('cntUsage', wt.DWORD), ('th32ThreadID', wt.DWORD),
                ('th32OwnerProcessID', wt.DWORD), ('tpBasePri', ctypes.c_long), ('tpDeltaPri', ctypes.c_long),
                ('dwFlags', wt.DWORD)]


class DEBUG_EVENT(ctypes.Structure):
    _fields_ = [('code', wt.DWORD), ('pid', wt.DWORD), ('tid', wt.DWORD), ('u', ctypes.c_ulonglong * 20)]


class EXCEPTION_POINTERS(ctypes.Structure):
    _fields_ = [('rec', ctypes.c_void_p), ('ctx', ctypes.c_void_p)]


class MDEI(ctypes.Structure):
    _pack_ = 4
    _fields_ = [('ThreadId', wt.DWORD), ('ExceptionPointers', ctypes.c_void_p), ('ClientPointers', wt.BOOL)]


H, P, SZ, DW = wt.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wt.DWORD
for name, res, args in [
        ('OpenProcess', H, [DW, wt.BOOL, DW]), ('OpenThread', H, [DW, wt.BOOL, DW]),
        ('CloseHandle', wt.BOOL, [H]), ('ReadProcessMemory', wt.BOOL, [H, P, P, SZ, ctypes.POINTER(SZ)]),
        ('VirtualQueryEx', SZ, [H, P, ctypes.POINTER(MBI), SZ]),
        ('CreateToolhelp32Snapshot', H, [DW, DW]),
        ('Process32FirstW', wt.BOOL, [H, P]), ('Process32NextW', wt.BOOL, [H, P]),
        ('Thread32First', wt.BOOL, [H, P]), ('Thread32Next', wt.BOOL, [H, P]),
        ('GetThreadTimes', wt.BOOL, [H, P, P, P, P]), ('GetProcessTimes', wt.BOOL, [H, P, P, P, P]),
        ('SuspendThread', DW, [H]), ('ResumeThread', DW, [H]), ('GetThreadContext', wt.BOOL, [H, P]),
        ('DebugActiveProcess', wt.BOOL, [DW]), ('DebugActiveProcessStop', wt.BOOL, [DW]),
        ('DebugSetProcessKillOnExit', wt.BOOL, [wt.BOOL]), ('WaitForDebugEvent', wt.BOOL, [P, DW]),
        ('ContinueDebugEvent', wt.BOOL, [DW, DW, DW]), ('GetExitCodeProcess', wt.BOOL, [H, P]),
        ('K32EnumProcessModulesEx', wt.BOOL, [H, P, DW, P, DW]),
        ('K32GetModuleBaseNameW', DW, [H, P, wt.LPWSTR, DW]),
        ('K32GetModuleInformation', wt.BOOL, [H, P, P, DW]),
        ('QueryFullProcessImageNameW', wt.BOOL, [H, DW, wt.LPWSTR, P]),
        ('SetThreadContext', wt.BOOL, [H, P]), ('LocalFree', P, [P]),
        ('CreateFileW', H, [wt.LPCWSTR, DW, DW, P, DW, DW, H])]:
    f = getattr(k32, name)
    f.restype, f.argtypes = res, args
k32.GetThreadDescription.restype, k32.GetThreadDescription.argtypes = ctypes.c_long, [H, ctypes.POINTER(ctypes.c_void_p)]
ntdll.NtQueryInformationThread.argtypes = [H, ctypes.c_int, P, wt.ULONG, P]
dbghelp.MiniDumpWriteDump.argtypes = [H, DW, H, DW, P, P, P]
dbghelp.MiniDumpWriteDump.restype = wt.BOOL

PROCESS_ALL = 0x1F0FFF
THREAD_ACCESS = 0x0002 | 0x0008 | 0x0040  # SUSPEND_RESUME | GET_CONTEXT | QUERY_INFORMATION
THREAD_SET = THREAD_ACCESS | 0x0010  # + SET_CONTEXT (debug registers, --guard)
CONTEXT_DEBUG = 0x100010
CTX_DR0, CTX_DR6, CTX_DR7 = 0x48, 0x68, 0x70
DR7_WRITE8 = 0x1 | (0x1 << 16) | (0x3 << 18)  # DR0 on, break on write, 8 bytes
DBG_CONTINUE, DBG_NOT_HANDLED = 0x00010002, 0x80010001
CONTEXT_SIZE, CONTEXT_FULL = 1232, 0x10000B
NAMES = {0xC8: 'engine fatal error (0xC8)', 0x80000003: 'breakpoint', 0xC0000005: 'access violation',
         0xC00000FF: 'bad function table (unwind)', 0xC00000FD: 'stack overflow', 0xC0000409: 'fail fast',
         0xE06D7363: 'C++ exception', 0x406D1388: 'thread name', 0x80000004: 'single step'}
FATAL_FIRST = {0xC8, 0x80000003, 0xC00000FF, 0xC00000FD, 0xC0000409}
QUIET = {0xE06D7363, 0x406D1388, 0x40010006, 0x4001000A}  # C++ exc., thread name, debug print

# Lua 5.1, x64 (CryEngine's Lua; numbers are float there, which does not move these offsets)
L_TT, L_STATUS, L_TOP, L_BASE, L_G, L_CI, L_SAVEDPC = 8, 10, 16, 24, 32, 40, 48
L_STACK_LAST, L_STACK, L_END_CI, L_BASE_CI, L_STACKSIZE, L_SIZE_CI, L_SIZE = 56, 64, 72, 80, 88, 92, 184
CI_BASE, CI_FUNC, CI_TOP, CI_SAVEDPC, CI_SIZE = 0, 8, 16, 24, 40
G_TOTALBYTES, G_PANIC, G_MAINTHREAD = 120, 152, 176
CL_ISC, CL_F, CL_P = 10, 32, 32
PR_CODE, PR_LINEINFO, PR_LOCVARS, PR_SOURCE, PR_SIZECODE, PR_SIZELINEINFO = 24, 40, 48, 64, 80, 84
PR_SIZELOCVARS, PR_LINEDEFINED = 92, 96  # lastlinedefined follows at 100
T_NIL, T_BOOL, T_LUD, T_NUMBER, T_STRING, T_TABLE, T_FUNCTION, T_USERDATA, T_THREAD = range(9)
TNAMES = ['nil', 'boolean', 'lightuserdata', 'number', 'string', 'table', 'function', 'userdata', 'thread']
LUA_STATUS = ['ok', 'yield', 'runtime error', 'syntax error', 'memory error', 'error in error handler']


def find_pid():
    snap = k32.CreateToolhelp32Snapshot(2, 0)
    try:
        e = PROCESSENTRY32W(dwSize=ctypes.sizeof(PROCESSENTRY32W))
        ok = k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            if e.szExeFile.lower() == EXE and e.th32ProcessID != os.getpid():
                return e.th32ProcessID
            ok = k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        k32.CloseHandle(snap)
    return None


class Proc:
    """Read-only view of the game process: memory, modules, threads."""

    def __init__(self, pid, handle=None):
        self.pid = pid
        self.h = handle or k32.OpenProcess(PROCESS_ALL, False, pid)
        if not self.h:
            raise OSError(ctypes.get_last_error(), 'OpenProcess failed for pid %d' % pid)
        self.mods = []
        self.load_modules()

    def read(self, addr, n):
        if not addr or n <= 0:
            return None
        buf = ctypes.create_string_buffer(n)
        got = SZ()
        if k32.ReadProcessMemory(self.h, P(addr), buf, n, ctypes.byref(got)) and got.value == n:
            return buf.raw
        return None

    def q(self, addr):
        b = self.read(addr, 8)
        return struct.unpack('<Q', b)[0] if b else None

    def load_modules(self):
        arr = (ctypes.c_void_p * 2048)()
        need = DW()
        if not k32.K32EnumProcessModulesEx(self.h, arr, ctypes.sizeof(arr), ctypes.byref(need), 3):
            return
        mods = []
        for i in range(min(need.value // 8, 2048)):
            mi = MODINFO()
            name = ctypes.create_unicode_buffer(260)
            if arr[i] and k32.K32GetModuleInformation(self.h, P(arr[i]), ctypes.byref(mi), ctypes.sizeof(mi)):
                k32.K32GetModuleBaseNameW(self.h, P(arr[i]), name, 260)
                mods.append((mi.base, mi.size, name.value))
        self.mods = sorted(mods)
        self.bases = [m[0] for m in self.mods]

    def sym(self, a):
        i = bisect.bisect_right(self.bases, a) - 1 if self.mods else -1
        if i >= 0:
            base, size, name = self.mods[i]
            if a < base + size:
                return '%s+0x%x' % (name, a - base)
        return None

    def regions(self, private_only=True):
        addr, mbi = 0x10000, MBI()
        while addr < 0x7FFFFFFF0000 and k32.VirtualQueryEx(self.h, P(addr), ctypes.byref(mbi), ctypes.sizeof(mbi)):
            base, size = mbi.BaseAddress or 0, mbi.RegionSize
            readable = mbi.Protect & 0xEE and not mbi.Protect & 0x101  # R/RW/WC/XR/XRW, no guard/noaccess
            if mbi.State == 0x1000 and readable and (not private_only or mbi.Type == 0x20000):
                yield base, size
            addr = base + size

    def threads(self):
        snap = k32.CreateToolhelp32Snapshot(4, 0)
        out = []
        try:
            e = THREADENTRY32(dwSize=ctypes.sizeof(THREADENTRY32))
            ok = k32.Thread32First(snap, ctypes.byref(e))
            while ok:
                if e.th32OwnerProcessID == self.pid:
                    out.append(e.th32ThreadID)
                ok = k32.Thread32Next(snap, ctypes.byref(e))
        finally:
            k32.CloseHandle(snap)
        return out

    def main_thread(self):
        best = None
        for tid in self.threads():
            th = k32.OpenThread(0x0040, False, tid)
            if not th:
                continue
            c, x, kk, u = (wt.FILETIME() for _ in range(4))
            if k32.GetThreadTimes(th, ctypes.byref(c), ctypes.byref(x), ctypes.byref(kk), ctypes.byref(u)):
                t = (c.dwHighDateTime << 32) | c.dwLowDateTime
                if best is None or t < best[0]:
                    best = (t, tid)
            k32.CloseHandle(th)
        return best[1] if best else None

    def uptime(self):
        c, x, kk, u = (wt.FILETIME() for _ in range(4))
        if k32.GetProcessTimes(self.h, ctypes.byref(c), ctypes.byref(x), ctypes.byref(kk), ctypes.byref(u)):
            return time.time() - (((c.dwHighDateTime << 32) | c.dwLowDateTime) / 1e7 - 11644473600)
        return 0


def thread_name(tid):
    th = k32.OpenThread(0x0800 | 0x0040, False, tid)  # QUERY_LIMITED_INFORMATION | QUERY_INFORMATION
    if not th:
        return ''
    try:
        ptr = ctypes.c_void_p()
        if k32.GetThreadDescription(th, ctypes.byref(ptr)) < 0 or not ptr.value:
            return ''
        name = ctypes.wstring_at(ptr.value)
        k32.LocalFree(ptr)
        return name
    finally:
        k32.CloseHandle(th)


def stack_base(th, proc):
    tbi = (ctypes.c_ubyte * 48)()
    if ntdll.NtQueryInformationThread(th, 0, tbi, 48, None) != 0:
        return None
    teb = struct.unpack_from('<Q', bytes(tbi), 8)[0]
    return proc.q(teb + 8)  # NT_TIB.StackBase


def thread_context(th):
    raw = ctypes.create_string_buffer(CONTEXT_SIZE + 16)
    addr = (ctypes.addressof(raw) + 15) & ~15
    struct.pack_into('<I', (ctypes.c_char * CONTEXT_SIZE).from_address(addr), 0x30, CONTEXT_FULL)
    if not k32.GetThreadContext(th, P(addr)):
        return None, None
    return bytes((ctypes.c_char * CONTEXT_SIZE).from_address(addr)), (raw, addr)


REGS = [('rax', 0x78), ('rcx', 0x80), ('rdx', 0x88), ('rbx', 0x90), ('rsp', 0x98), ('rbp', 0xA0),
        ('rsi', 0xA8), ('rdi', 0xB0)] + [('r%d' % i, 0xB8 + 8 * (i - 8)) for i in range(8, 16)] + [('rip', 0xF8)]


# ---------------------------------------------------------------- Lua 5.1 state reader

def lua_string(proc, ts, limit=300):
    hdr = proc.read(ts, 24)
    if not hdr or hdr[8] != T_STRING:
        return None
    n = struct.unpack_from('<Q', hdr, 16)[0]
    if n > 1 << 20:
        return None
    data = proc.read(ts + 24, min(n, limit))
    return data.decode('latin-1') + ('...' if n > limit else '') if data is not None else None


def lua_state(proc, a):
    """The lua_State at a, or None if the memory there does not look like one."""
    b = proc.read(a, L_SIZE)
    if not b or b[L_TT] != T_THREAD or b[L_STATUS] > 5:
        return None
    g = lambda o: struct.unpack_from('<Q', b, o)[0]
    top, base, G, ci, stack_last, stack = g(L_TOP), g(L_BASE), g(L_G), g(L_CI), g(L_STACK_LAST), g(L_STACK)
    end_ci, base_ci = g(L_END_CI), g(L_BASE_CI)
    stacksize, size_ci = struct.unpack_from('<ii', b, L_STACKSIZE)
    if not (G and stack and base_ci and stack <= base <= top <= stack_last + 16 * 6 and base_ci <= ci <= end_ci):
        return None
    if (ci - base_ci) % CI_SIZE or (end_ci - base_ci) % CI_SIZE or stacksize <= 0 or size_ci <= 0:
        return None
    if (stack_last - stack) // 16 != stacksize - 6 or (end_ci - base_ci) // CI_SIZE != size_ci - 1:
        return None
    return dict(addr=a, status=b[L_STATUS], top=top, base=base, G=G, ci=ci, savedpc=g(L_SAVEDPC),
                stack=stack, stack_last=stack_last, base_ci=base_ci, end_ci=end_ci)


def lua_value(proc, tv):
    b = proc.read(tv, 16)
    if not b:
        return '?'
    v, tt = struct.unpack_from('<Qi', b)
    if tt == T_STRING:
        s = lua_string(proc, v)
        return 'string %r' % s if s is not None else 'string ?'
    if tt == T_NUMBER:
        return 'number %g' % struct.unpack_from('<f', b)[0]
    if tt == T_BOOL:
        return 'boolean %s' % bool(v & 0xFFFFFFFF)
    return TNAMES[tt] if 0 <= tt < len(TNAMES) else 'type %d' % tt


def lua_table(proc, t, limit=24):
    """A Lua 5.1 table's entries as 'key = value' lines (array part, then hash part)."""
    h = proc.read(t, 64)
    if not h or h[8] != T_TABLE:
        return ['(table not readable)']
    lsizenode = h[11]
    meta, arr, node = struct.unpack_from('<QQQ', h, 16)
    sizearray = struct.unpack_from('<i', h, 56)[0]
    out = []
    if meta:
        out.append('(has a metatable 0x%x)' % meta)
    for i in range(min(max(sizearray, 0), limit)):
        v = lua_value(proc, arr + 16 * i)
        if v != 'nil':
            out.append('[%d] = %s' % (i + 1, v))
    for i in range(min(1 << lsizenode, 4096)):
        if len(out) >= limit:
            out.append('...')
            break
        b = proc.read(node + 40 * i, 40)  # Node {TValue i_val; TKey {Value; int tt; Node *next}}
        if not b or struct.unpack_from('<i', b, 8)[0] == T_NIL:
            continue
        kv, ktt = struct.unpack_from('<Qi', b, 16)
        key = repr(lua_string(proc, kv, 80)) if ktt == T_STRING else lua_value(proc, node + 40 * i + 16)
        out.append('%s = %s' % (key, lua_value(proc, node + 40 * i)))
    return out or ['(empty table)']


def lua_frame(proc, st, ci_addr, cib, pc_hint=None):
    """One CallInfo -> text, or None when it does not point at a function on this stack."""
    func = struct.unpack_from('<Q', cib, CI_FUNC)[0]
    if not st['stack'] <= func <= st['stack_last']:
        return None
    tv = proc.read(func, 16)
    if not tv:
        return None
    cl, tt = struct.unpack_from('<Qi', tv)
    if tt != T_FUNCTION:
        return None
    clb = proc.read(cl, 48)
    if not clb or clb[8] != T_FUNCTION:
        return None
    if clb[CL_ISC]:
        f = struct.unpack_from('<Q', clb, CL_F)[0]
        return '[C] %s' % (proc.sym(f) or hex(f))
    p = struct.unpack_from('<Q', clb, CL_P)[0]
    pb = proc.read(p, 104)
    if not pb:
        return None
    code, lineinfo, locvars, source = (struct.unpack_from('<Q', pb, o)[0]
                                       for o in (PR_CODE, PR_LINEINFO, PR_LOCVARS, PR_SOURCE))
    sizecode, sizeline = struct.unpack_from('<ii', pb, PR_SIZECODE)
    sizelocvars = struct.unpack_from('<i', pb, PR_SIZELOCVARS)[0]
    first, last = struct.unpack_from('<ii', pb, PR_LINEDEFINED)
    src = lua_string(proc, source, 200) or '?'
    line = pc_i = None
    for pc in (struct.unpack_from('<Q', cib, CI_SAVEDPC)[0], pc_hint):
        if pc and code < pc <= code + 4 * sizecode:
            pc_i = (pc - code) // 4 - 1  # savedpc points at the next instruction
            if lineinfo and 0 <= pc_i < sizeline:  # KCD2 strips lineinfo even with -lua_storedebug 1
                lb = proc.read(lineinfo + 4 * pc_i, 4)
                line = struct.unpack('<i', lb)[0] if lb else None
            break
    text = '%s:%d' % (src, line) if line is not None else src
    text += ', function at lines %d-%d' % (first, last) if first else ', main chunk'
    if pc_i is not None:
        text += ', instruction %d of %d' % (pc_i + 1, sizecode)
    names = []
    if locvars and 0 < sizelocvars < 256:  # LocVar {TString *varname; int startpc; int endpc;}
        raw = proc.read(locvars, 16 * sizelocvars) or b''
        for j in range(len(raw) // 16):
            ts, sp, ep = struct.unpack_from('<Qii', raw, 16 * j)
            if pc_i is None or sp <= pc_i < ep:
                names.append(lua_string(proc, ts, 40) or '?')
    if names:
        text += '; locals: ' + ', '.join(names[:12])
    return text


def lua_report(proc, st, out):
    G = st['G']
    total = proc.q(G + G_TOTALBYTES)
    panic, main = proc.q(G + G_PANIC), proc.q(G + G_MAINTHREAD)
    out.append('lua_State 0x%x (%s, status %s)%s' % (
        st['addr'], 'main' if main == st['addr'] else 'coroutine', LUA_STATUS[st['status']],
        ', Lua heap %.1f MB' % (total / MB) if total and total < 1 << 40 else ''))
    if panic:
        out.append('  panic handler %s' % (proc.sym(panic) or hex(panic)))
    if st['top'] > st['stack']:
        out.append('  top of stack (error object at a panic): %s' % lua_value(proc, st['top'] - 16))
        tv = proc.read(st['top'] - 16, 16)
        if tv and struct.unpack_from('<i', tv, 8)[0] == T_TABLE:
            out.extend('    ' + line for line in lua_table(proc, struct.unpack_from('<Q', tv)[0]))
    depth = (st['ci'] - st['base_ci']) // CI_SIZE
    if depth:  # live chain: base_ci+1 .. ci
        out.append('  call chain (live, %d frames, innermost last):' % depth)
        last, stop = st['ci'], st['ci']
    else:  # reset by the error: read the stale CallInfo array while it stays consistent
        out.append('  call chain reset (panic); stale CallInfo frames, innermost last')
        out.append('  (the last entries may be left over from an older, deeper call):')
        stop = st['end_ci']
    frames = []
    a, prev_base = st['base_ci'] + CI_SIZE, 0
    while a <= stop and len(frames) < 64:
        cib = proc.read(a, CI_SIZE)
        if not cib:
            break
        base = struct.unpack_from('<Q', cib, CI_BASE)[0]
        if base <= prev_base and not depth:
            break
        hint = st['savedpc'] if (depth and a == st['ci']) else None
        fr = lua_frame(proc, st, a, cib, hint)
        if fr is None:
            if not depth:
                break
            fr = '?'
        frames.append((a, fr))
        prev_base = base
        a += CI_SIZE
    if not depth and frames:  # the innermost stale Lua frame: try the state's saved pc too
        a, _ = frames[-1]
        fr = lua_frame(proc, st, a, proc.read(a, CI_SIZE), st['savedpc'])
        frames[-1] = (a, fr or frames[-1][1])
    for _, fr in frames:
        out.append('    ' + fr)
    if not frames:
        out.append('    (none)')


def find_states(proc, words):
    seen, found = set(), []
    for w in words:
        if w in seen or w < 0x10000 or w > 0x7FFFFFFFFFFF or w & 7:
            continue
        seen.add(w)
        st = lua_state(proc, w)
        if st:
            found.append(st)
    return found


# ---------------------------------------------------------------- memory scan for Lua errors

ERR_KEYS = [b'attempt to ', b'bad argument #', b'stack traceback:', b'stack overflow', b'table index is ',
            b'not enough memory', b'error in error handling', b'Lua error']
ERR_RE = re.compile(rb'[\x20-\x7e\t\n]{0,240}(?:attempt to |bad argument #|stack traceback:|stack overflow|'
                    rb'table index is |not enough memory|error in error handling|Lua error)[\x20-\x7e\t\n]{0,400}')


def scan_errors(proc, budget_s=120):
    """Unique Lua error texts in the game's private memory -> Counter."""
    hits, t0, done = collections.Counter(), time.time(), 0
    chunk = 16 * MB
    for base, size in proc.regions():
        for off in range(0, size, chunk):
            n = min(chunk + 1024, size - off)
            data = proc.read(base + off, n)
            if not data:
                continue
            done += n
            for key in ERR_KEYS:
                i = data.find(key)
                while i >= 0:
                    m = ERR_RE.search(data, max(0, i - 240), i + 420)
                    if m:
                        text = m.group(0).decode('latin-1').strip()
                        if '.lua' in text or 'string "' in text or 'Lua error' in text:
                            hits[text[:600]] += 1
                    i = data.find(key, i + len(key))
        if time.time() - t0 > budget_s:
            hits['(scan stopped after %d s, %d MB read)' % (budget_s, done // MB)] += 1
            break
    return hits, done


# ---------------------------------------------------------------- reports

def outdir():
    d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'notes', 'crashcatch')
    os.makedirs(d, exist_ok=True)
    return d


def thread_report(proc, tid, out, ctx=None):
    th = k32.OpenThread(THREAD_ACCESS, False, tid)
    if not th:
        out.append('thread %d: cannot open' % tid)
        return [], None
    try:
        if ctx is None:
            ctx, _ = thread_context(th)
        sb = stack_base(th, proc)
    finally:
        k32.CloseHandle(th)
    if not ctx:
        out.append('thread %d: no context' % tid)
        return [], None
    regs = {n: struct.unpack_from('<Q', ctx, o)[0] for n, o in REGS}
    out.append('thread %d  rip %s' % (tid, proc.sym(regs['rip']) or hex(regs['rip'])))
    out.append('  ' + ' '.join('%s=%x' % (n, regs[n]) for n in ('rax', 'rcx', 'rdx', 'r8', 'r9', 'rsp')))
    rsp = regs['rsp']
    size = min((sb - rsp) if sb and sb > rsp else 256 * 1024, 1024 * 1024)
    stack = proc.read(rsp, size) or proc.read(rsp, 64 * 1024) or b''
    words = list(struct.unpack('<%dQ' % (len(stack) // 8), stack[:len(stack) // 8 * 8]))
    rets = []
    for i, w in enumerate(words):
        s = proc.sym(w)
        if s and not s.startswith(('ntdll', 'KERNELBASE', 'kernel32')) or (s and len(rets) < 4):
            rets.append('+%05x %s' % (i * 8, s))
    out.append('  return addresses on the stack (%d KB read):' % (len(stack) // 1024))
    out.extend('    ' + r for r in rets[:48])
    return list(regs.values()) + words, regs


def capture(proc, ev_rec, tid, first, dbg_strings, args, why):
    code = struct.unpack_from('<I', ev_rec, 0)[0]
    addr = struct.unpack_from('<Q', ev_rec, 16)[0]
    stamp = time.strftime('%Y-%m-%d_%H-%M-%S')
    out = ['crashcatch report %s' % time.strftime('%Y-%m-%d %H:%M:%S'),
           'pid %d, uptime %.1f min' % (proc.pid, proc.uptime() / 60),
           '%s: %s at %s, %s chance, thread %d %s' % (why, NAMES.get(code, '0x%08X' % code),
                                                     proc.sym(addr) or hex(addr), 'first' if first else 'second',
                                                     tid, repr(thread_name(tid))), '']
    proc.load_modules()
    th = k32.OpenThread(THREAD_ACCESS, False, tid)
    ctx, keep = thread_context(th) if th else (None, None)
    if th:
        k32.CloseHandle(th)
    words, regs = thread_report(proc, tid, out, ctx)
    out.append('')
    states = find_states(proc, words)
    if not states:
        out.append('no lua_State referenced from this thread')
    for st in states:
        lua_report(proc, st, out)
        out.append('')
    if dbg_strings:
        out.append('last debug output:')
        out.extend('  ' + s for s in list(dbg_strings)[-30:])
        out.append('')
    if not args.no_scan and code != 0x80000003:  # a breakpoint may not be fatal: keep the freeze short
        print('scanning the game memory for Lua errors ...')
        hits, done = scan_errors(proc)
        out.append('Lua error texts in memory (%d MB scanned, %d unique):' % (done // MB, len(hits)))
        for text, n in hits.most_common(40):
            out.append('  %3dx %s' % (n, text.replace('\n', ' | ')))
        out.append('')
    base = os.path.join(outdir(), '%s_%08X' % (stamp, code))
    if ctx is not None:
        out.append('minidump: %s' % write_dump(proc, tid, ev_rec, keep, base + '.dmp', args.full))
    with open(base + '.txt', 'w', encoding='utf-8') as f:
        f.write('\n'.join(out) + '\n')
    for line in out[:60]:
        print(line[:150])
    print('report: %s.txt' % base)


def write_dump(proc, tid, ev_rec, keep, path, full):
    rec = ctypes.create_string_buffer(ev_rec[:152], 152)
    ptrs = EXCEPTION_POINTERS(ctypes.addressof(rec), keep[1])
    info = MDEI(tid, ctypes.addressof(ptrs), False)
    kind = 0x2 if full else (0x1 | 0x4 | 0x20 | 0x40 | 0x1000)  # full, or data segs+handles+unloaded+indirect+thread info
    h = k32.CreateFileW(path, 0x40000000, 0, None, 2, 0x80, None)
    if h in (None, wt.HANDLE(-1).value):
        return 'cannot create %s' % path
    try:
        ok = dbghelp.MiniDumpWriteDump(proc.h, proc.pid, h, kind, ctypes.byref(info), None, None)
    finally:
        k32.CloseHandle(h)
    return path if ok else 'MiniDumpWriteDump failed (%d)' % ctypes.get_last_error()


# ---------------------------------------------------------------- guard: Lua off the main thread

def find_main_state(proc, tries=6000, wait=0.005):
    """Sample the thread named Main until its stack shows the main lua_State -> (state addr, Main tid)."""
    main = next((t for t in proc.threads() if thread_name(t) == 'Main'), None) or proc.main_thread()
    th = k32.OpenThread(THREAD_ACCESS, False, main)
    sb = stack_base(th, proc)
    try:
        for _ in range(tries):
            if k32.SuspendThread(th) == 0xFFFFFFFF:
                break
            try:
                ctx, _ = thread_context(th)
                rsp = struct.unpack_from('<Q', ctx, 0x98)[0] if ctx else 0
                stack = proc.read(rsp, min(sb - rsp, 256 * 1024)) if sb and rsp and sb > rsp else None
            finally:
                k32.ResumeThread(th)
            if stack:
                words = struct.unpack('<%dQ' % (len(stack) // 8), stack[:len(stack) // 8 * 8])
                for st in find_states(proc, [struct.unpack_from('<Q', ctx, o)[0] for _, o in REGS] + list(words)):
                    if proc.q(st['G'] + G_MAINTHREAD) == st['addr']:
                        return st['addr'], main
            time.sleep(wait)
    finally:
        k32.CloseHandle(th)
    return None, main


class Guard:
    """A hardware write breakpoint on the main lua_State's `top` in every thread but Main.

    CryEngine's Lua is single-threaded: only Main may touch the state. Every Lua API call
    writes L->top, so a hit names a thread that runs Lua beside Main (a race that can
    corrupt the state). Debug registers are per thread: Main runs at full speed; a thread
    is disarmed after `limit` hits so a busy one cannot slow the game down.
    """

    def __init__(self, proc, L, main, limit):
        self.proc, self.L, self.main, self.limit = proc, L, main, limit
        self.on, self.hits, self.sigs, self.names = set(), collections.Counter(), collections.Counter(), {}
        self.path = os.path.join(outdir(), time.strftime('%Y-%m-%d_%H-%M-%S') + '_guard.txt')

    def set(self, tid, enable):
        th = k32.OpenThread(THREAD_SET, False, tid)
        if not th:
            return False
        raw = ctypes.create_string_buffer(CONTEXT_SIZE + 16)
        a = (ctypes.addressof(raw) + 15) & ~15
        buf = (ctypes.c_char * CONTEXT_SIZE).from_address(a)
        ok = False
        suspended = k32.SuspendThread(th) != 0xFFFFFFFF
        try:
            struct.pack_into('<I', buf, 0x30, CONTEXT_DEBUG)
            if k32.GetThreadContext(th, P(a)):
                dr7 = struct.unpack_from('<Q', buf, CTX_DR7)[0] & ~0xF0003  # DR0 slot only
                if enable:
                    struct.pack_into('<Q', buf, CTX_DR0, self.L + L_TOP)
                    dr7 |= DR7_WRITE8
                struct.pack_into('<Q', buf, CTX_DR7, dr7)
                struct.pack_into('<I', buf, 0x30, CONTEXT_DEBUG)
                ok = bool(k32.SetThreadContext(th, P(a)))
        finally:
            if suspended:
                k32.ResumeThread(th)
            k32.CloseHandle(th)
        if ok and enable:
            self.on.add(tid)
        elif ok:
            self.on.discard(tid)
        return ok

    def arm(self, tid):
        if tid != self.main:
            self.set(tid, True)

    def arm_all(self):
        for tid in self.proc.threads():
            self.arm(tid)
        return len(self.on)

    def disarm_all(self):
        for tid in list(self.on):
            self.set(tid, False)

    def hit(self, tid):
        """A single-step event on a guarded thread: record who wrote L->top."""
        name = self.names.get(tid) or self.names.setdefault(tid, thread_name(tid) or '?')
        self.hits[tid] += 1
        out = []
        words, regs = thread_report(self.proc, tid, out)
        rets = [l.split()[-1] for l in out[2:] if l.startswith('    +')]
        sig = (name,) + tuple(rets[:8])
        self.sigs[sig] += 1
        if self.sigs[sig] == 1:
            st = lua_state(self.proc, self.L)
            block = ['guard hit %s: thread %d %r writes L->top' % (time.strftime('%H:%M:%S'), tid, name)] + out
            if st:
                lua_report(self.proc, st, block)
            with open(self.path, 'a', encoding='utf-8') as f:
                f.write('\n'.join(block) + '\n\n')
            print('GUARD: thread %d %r touches Lua at %s (new call site; details in %s)' % (
                tid, name, rets[1] if len(rets) > 1 else '?', os.path.basename(self.path)))
        if self.hits[tid] >= self.limit:
            self.set(tid, False)
            print('GUARD: thread %d %r disarmed after %d hits' % (tid, name, self.hits[tid]))

    def summary(self):
        return ', '.join('%d %r x%d' % (t, self.names.get(t, '?'), n) for t, n in self.hits.most_common(10)) or 'none'


# ---------------------------------------------------------------- modes

def watch(args):
    pid = find_pid()
    if not pid:
        print('waiting for KingdomCome.exe ...')
    while not pid:
        time.sleep(3)
        pid = find_pid()
    time.sleep(1)
    proc = Proc(pid)
    guard = None
    if args.guard:
        L, main = (args.guard_at, proc.main_thread()) if args.guard_at else find_main_state(proc)
        if not L:
            sys.exit('--guard: no main lua_State found on the Main thread (is a save loaded?)')
        guard = Guard(proc, L, main, args.guard_limit)
    if not k32.DebugActiveProcess(pid):
        sys.exit('DebugActiveProcess failed (%d)' % ctypes.get_last_error())
    k32.DebugSetProcessKillOnExit(False)
    print('attached to pid %d; Ctrl+C (or a file notes/crashcatch/STOP) detaches, the game keeps running' % pid)
    stop_file, next_check = os.path.join(outdir(), 'STOP'), 0
    ev = DEBUG_EVENT()
    attach_bp, captured = True, set()
    dbg_strings = collections.deque(maxlen=200)
    stats = collections.Counter()
    pending = None
    try:
        while True:
            if time.time() > next_check:
                next_check = time.time() + 1
                if os.path.exists(stop_file):
                    os.remove(stop_file)
                    raise KeyboardInterrupt
            if not k32.WaitForDebugEvent(ctypes.byref(ev), 500):
                continue
            pending = (ev.pid, ev.tid)
            u = bytes(ev.u)
            status = DBG_CONTINUE
            if ev.code == 1:  # exception
                code, first = struct.unpack_from('<I', u, 0)[0], struct.unpack_from('<I', u, 152)[0]
                addr = struct.unpack_from('<Q', u, 16)[0]
                stats[code] += 1
                if code == 0x80000003 and attach_bp:
                    attach_bp = False
                    if guard:  # the whole process is stopped here: arm every thread but Main
                        print('guard: lua_State 0x%x, Main thread %d; %d threads armed (write on L->top)' % (
                            guard.L, guard.main, guard.arm_all()))
                elif code == 0x80000004 and guard and ev.tid in guard.on:
                    guard.hit(ev.tid)
                elif code in QUIET:
                    status = DBG_NOT_HANDLED
                else:
                    key = (code, addr)
                    fatal = not first or code in FATAL_FIRST
                    if fatal and key not in captured:
                        captured.add(key)
                        capture(proc, u, ev.tid, first, dbg_strings, args, 'caught')
                    elif first and code == 0xC0000005 and stats[code] <= 20:
                        print('first-chance access violation at %s (passed on)' % (proc.sym(addr) or hex(addr)))
                    status = DBG_CONTINUE if code == 0x80000003 else DBG_NOT_HANDLED
            elif ev.code == 2 and guard:  # a new thread
                guard.arm(ev.tid)
            elif ev.code in (3, 6):  # create process / load dll: close the file handle
                hf = struct.unpack_from('<Q', u, 0)[0]
                if hf:
                    k32.CloseHandle(hf)
                if ev.code == 6:
                    proc.load_modules()
            elif ev.code == 8:  # OutputDebugString
                ptr, uni, n = struct.unpack_from('<QHH', u, 0)
                data = proc.read(ptr, min(n * (2 if uni else 1), 1024))
                if data:
                    s = data.decode('utf-16-le' if uni else 'latin-1', 'replace').rstrip('\x00\r\n')
                    dbg_strings.append(time.strftime('%H:%M:%S ') + s[:300])
            elif ev.code == 5:  # exit process
                code = struct.unpack_from('<I', u, 0)[0]
                k32.ContinueDebugEvent(ev.pid, ev.tid, DBG_CONTINUE)
                pending = None
                print('game exited (code 0x%X); exceptions seen: %s' % (code, ', '.join(
                    '%s x%d' % (NAMES.get(c, '0x%X' % c), n) for c, n in stats.most_common(6))))
                if guard:
                    print('guard hits: %s' % guard.summary())
                return
            k32.ContinueDebugEvent(ev.pid, ev.tid, status)
            pending = None
    except KeyboardInterrupt:
        if pending:
            k32.ContinueDebugEvent(pending[0], pending[1], DBG_NOT_HANDLED if ev.code == 1 else DBG_CONTINUE)
        if guard:  # an armed thread without a debugger would die on its next hit
            guard.disarm_all()
            print('guard hits: %s' % guard.summary())
        k32.DebugActiveProcessStop(pid)
        print('\ndetached; the game keeps running')


def sample(args):
    pid = find_pid()
    if not pid:
        sys.exit('KingdomCome.exe is not running')
    proc = Proc(pid)
    tid = proc.main_thread()
    th = k32.OpenThread(THREAD_ACCESS, False, tid)
    sb = stack_base(th, proc)
    print('pid %d, main thread %d, %d samples' % (pid, tid, args.sample))
    chains, states, hits = collections.Counter(), {}, 0
    for i in range(args.sample):
        if k32.SuspendThread(th) == 0xFFFFFFFF:
            break
        try:
            ctx, _ = thread_context(th)
            rsp = struct.unpack_from('<Q', ctx, 0x98)[0] if ctx else 0
            size = min(sb - rsp, 256 * 1024) if sb and rsp and sb > rsp else 0
            stack = proc.read(rsp, size) if size else None
        finally:
            k32.ResumeThread(th)
        if stack:
            words = struct.unpack('<%dQ' % (len(stack) // 8), stack[:len(stack) // 8 * 8])
            regs = [struct.unpack_from('<Q', ctx, o)[0] for _, o in REGS]
            found = find_states(proc, list(regs) + list(words))
            if found:
                hits += 1
            for st in found:
                out = []
                lua_report(proc, st, out)
                states[st['addr']] = out[0]
                chains['\n'.join(out[1:])] += 1
        time.sleep(args.wait)
    k32.CloseHandle(th)
    print('lua_State found in %d of %d samples' % (hits, args.sample))
    for line in states.values():
        print(line)
    for chain, n in chains.most_common(args.top):
        print('--- %dx\n%s' % (n, chain))


def scan(args):
    pid = find_pid()
    if not pid:
        sys.exit('KingdomCome.exe is not running')
    proc = Proc(pid, k32.OpenProcess(0x0400 | 0x0010, False, pid))
    t0 = time.time()
    hits, done = scan_errors(proc, budget_s=args.budget)
    print('%d MB scanned in %.0f s, %d unique Lua error texts' % (done // MB, time.time() - t0, len(hits)))
    for text, n in hits.most_common(args.top):
        print('%4dx %s' % (n, text.replace('\n', ' | ')[:400]))


def main(argv=None):
    global EXE
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--scan', action='store_true', help='scan the live game once for Lua error texts')
    ap.add_argument('--sample', type=int, default=0, help='suspend the main thread N times, show Lua stacks')
    ap.add_argument('--wait', type=float, default=0.05, help='seconds between samples (default 0.05)')
    ap.add_argument('--top', type=int, default=30, help='lines to show for --scan / --sample')
    ap.add_argument('--budget', type=int, default=300, help='seconds a --scan may take (default 300)')
    ap.add_argument('--no-scan', action='store_true', help='on a crash, skip the memory scan')
    ap.add_argument('--full', action='store_true', help='on a crash, write a full-memory dump (~20 GB)')
    ap.add_argument('--guard', action='store_true',
                    help='watch mode: report every thread but Main that touches the main lua_State')
    ap.add_argument('--guard-limit', type=int, default=50, help='disarm a thread after N guard hits (default 50)')
    ap.add_argument('--exe', default=EXE, help=argparse.SUPPRESS)  # another process name, for tests
    ap.add_argument('--guard-at', type=lambda v: int(v, 16), help=argparse.SUPPRESS)  # fake state address, tests
    args = ap.parse_args(argv)
    EXE = args.exe.lower()
    if os.name != 'nt' or struct.calcsize('P') != 8:
        sys.exit('crashcatch: 64-bit Python on Windows only')
    if args.scan:
        scan(args)
    elif args.sample:
        sample(args)
    else:
        watch(args)


if __name__ == '__main__':
    main()
