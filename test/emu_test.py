#!/usr/bin/env python3
"""
End-to-end test of the *compiled 68000 library* on an emulated CPU (Musashi via
machine68k), with fake exec/dos/graphics/keymap libraries.

  * the hunk file is parsed/relocated by amitools' independent loader
  * the RomTag is located and exec's InitResident/MakeLibrary is emulated
  * every XEM vector is called through the library jump table with Amiga
    register conventions; D2-D7/A2-A6 and the stack must be preserved
  * pixels produced by the library are compared with the portable engine
    built natively (test/host_dump) for identical byte streams, incl. random
"""
import os
import random
import struct
import subprocess
import sys

import machine68k as m
from machine68k import Register as R
from amitools.binfmt.BinFmt import BinFmt
from amitools.binfmt.Relocate import Relocate

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
LIB = os.environ.get("XLIB") or os.path.join(ROOT, "xemviewdata.library")
HOSTDUMP = os.path.join(HERE, "host_dump")

# ---------------------------------------------------------------- memory map
EXEC, DOS, GFX, KEY = 0x10000, 0x11000, 0x12000, 0x13000
CODE, BSS = 0x20000, 0x40000
WIN, RP, FONT, XIO, SIG = 0x60000, 0x61000, 0x62000, 0x63000, 0x64000
FONTDATA, FONTLOC = 0x70000, 0x78000
STACK = 0x0F0000
ENDTRAP = 0x0F00
HEAP = 0x100000
IMSG, IEV = 0x65000, 0x65100

mc = m.Machine(m.CPUType.M68000, 8192)
mem, cpu, tr = mc.mem, mc.cpu, mc.traps
END = mc.create_execute_end("done")
tr_end = tr.alloc(lambda op, pc: END)
mem.w16(ENDTRAP, 0xA000 | tr_end)

fails = 0
checks = 0
CYC = [0]


def check(cond, msg):
    global fails, checks
    checks += 1
    if not cond:
        fails += 1
        print("  FAIL:", msg)


def reg(r):
    return cpu.r_reg(r) & 0xFFFFFFFF


def setreg(r, v):
    cpu.w_reg(r, v & 0xFFFFFFFF)


def cstr(addr):
    out = bytearray()
    while mem.r8(addr):
        out.append(mem.r8(addr))
        addr += 1
    return out.decode("latin-1")


# ---------------------------------------------------------------- fake libs
heap_ptr = [HEAP]
log = {"allocs": [], "frees": [], "beeps": 0, "macro": [], "removed": []}
opened_libs = []


def stub(addr, fn):
    tid = tr.alloc(fn)
    mem.w16(addr, 0xA000 | tid)
    mem.w16(addr + 2, 0x4E75)


def unexpected(name):
    def f(op, pc):
        raise RuntimeError("unexpected library call " + name)
    return f


def fake_lib(base, table, nslots=120):
    for i in range(1, nslots):
        lvo = 6 * i
        if lvo in table:
            stub(base - lvo, table[lvo])
        else:
            stub(base - lvo, unexpected("%#x -%d" % (base, lvo)))


# exec
def x_alloc(op, pc):
    size, flags = reg(R.D0), reg(R.D1)
    p = (heap_ptr[0] + 3) & ~3
    heap_ptr[0] = p + size
    mem.w_block(p, bytes(size)) if flags & 0x10000 else None
    log["allocs"].append((p, size, flags))
    setreg(R.D0, p)


def x_free(op, pc):
    log["frees"].append((reg(R.A1), reg(R.D0)))


libnames = {"dos.library": DOS, "graphics.library": GFX, "keymap.library": KEY}


def x_open(op, pc):
    n = cstr(reg(R.A1))
    b = libnames.get(n, 0)
    if b:
        opened_libs.append(n)
    setreg(R.D0, b)


def x_close(op, pc):
    opened_libs.append("close:%#x" % reg(R.A1))


def x_remove(op, pc):
    log["removed"].append(reg(R.A1))



# exec: message ports + timer.device (fake). One timer request at a time.
T = dict(ports=0, reqs=0, opened=0, closed=0, sent=[], aborted=0, waited=0, pending=None, queue=[],
         sigbit=20, port=0, req=0, deleted_port=0, deleted_req=0, devname=None)


def _alloc(size):
    p = (heap_ptr[0] + 3) & ~3
    heap_ptr[0] = p + size
    mem.w_block(p, bytes(size))
    return p


def x_createport(op, pc):
    T["ports"] += 1
    T["port"] = _alloc(34)
    mem.w8(T["port"] + 15, T["sigbit"])
    setreg(R.D0, T["port"])


def x_deleteport(op, pc):
    check(reg(R.A0) == T["port"], "DeleteMsgPort gets our port")
    T["deleted_port"] += 1


def x_createio(op, pc):
    check(reg(R.A0) == T["port"], "CreateIORequest port in A0")
    check(reg(R.D0) >= 40, "timerequest size >= 40 (%d)" % reg(R.D0))
    T["reqs"] += 1
    T["req"] = _alloc(reg(R.D0))
    mem.w32(T["req"] + 14, T["port"])
    setreg(R.D0, T["req"])


def x_deleteio(op, pc):
    check(reg(R.A0) == T["req"], "DeleteIORequest gets our request")
    T["deleted_req"] += 1


def x_opendev(op, pc):
    T["devname"] = cstr(reg(R.A0))
    check(reg(R.A1) == T["req"], "OpenDevice request in A1")
    check(reg(R.D0) == 0, "timer unit 0 (UNIT_VBLANK)")
    T["opened"] += 1
    setreg(R.D0, 0)


def x_closedev(op, pc):
    check(reg(R.A1) == T["req"], "CloseDevice request in A1")
    T["closed"] += 1


def x_sendio(op, pc):
    check(reg(R.A1) == T["req"], "SendIO request in A1")
    check(T["pending"] is None, "never two timer requests in flight")
    check(mem.r16(T["req"] + 28) == 9, "io_Command = TR_ADDREQUEST")
    T["sent"].append(mem.r32(T["req"] + 32) * 1000000 + mem.r32(T["req"] + 36))
    T["pending"] = T["req"]


def x_abortio(op, pc):
    T["aborted"] += 1
    if T["pending"] is not None:
        T["pending"] = None
        T["queue"].append(T["req"])


def x_waitio(op, pc):
    T["waited"] += 1
    check(reg(R.A1) == T["req"], "WaitIO request in A1")
    if T["req"] in T["queue"]:
        T["queue"].remove(T["req"])
    check(T["pending"] is None, "WaitIO only after the request completed/aborted")
    setreg(R.D0, 0)


def x_getmsg(op, pc):
    check(reg(R.A0) == T["port"], "GetMsg port in A0")
    setreg(R.D0, T["queue"].pop(0) if T["queue"] else 0)


def timer_fire():
    """the timer.device completes the pending request"""
    check(T["pending"] is not None, "timer fire: a request was pending")
    if T["pending"] is not None:
        T["queue"].append(T["pending"])
        T["pending"] = None


# exec: semaphores, Wait, Signal -- and the flash "process" (run by the test, see run_flash_process)
SEM = {}                 # semaphore address -> nest count
P = dict(entry=None, name=None, stack=None, created=0, signalled=0, script=None, hook=None, waits=0,
         quit_ptr=0, PROC=0x66000)
SIGBIT = 1 << T["sigbit"]


def x_initsem(op, pc):
    SEM[reg(R.A0)] = 0


def x_obtain(op, pc):
    a = reg(R.A0)
    check(a in SEM, "ObtainSemaphore on an initialised semaphore")
    SEM[a] = SEM.get(a, 0) + 1


def x_release(op, pc):
    a = reg(R.A0)
    check(SEM.get(a, 0) > 0, "ReleaseSemaphore matches an Obtain")
    SEM[a] = SEM.get(a, 0) - 1


def x_signal(op, pc):
    if reg(R.A1) == P["PROC"]:
        check(reg(R.D0) == 0x1000, "stop signals CTRL_C to the flash process")
        check(all(v == 0 for v in SEM.values()), "no semaphore held while stopping the flash process (deadlock!)")
        P["signalled"] += 1


def x_wait(op, pc):
    """the flash process blocks: the test script says what woke it"""
    k = P["waits"]
    P["waits"] += 1
    if os.environ.get("TRACE"): print("   WAIT k=%d d0=%#x pc=%#x script=%s" % (k, reg(R.D0), pc, P["script"]))
    if P["hook"]:
        P["hook"](k)
    ev = P["script"].pop(0) if P["script"] else "quit"
    check(reg(R.D0) == SIGBIT | 0x1000 or ev == "x", "Wait mask = timer bit | CTRL_C (%#x)" % reg(R.D0))
    if ev == "fire":
        timer_fire()
        setreg(R.D0, SIGBIT)
    else:                                # quit
        mem.w32(P["quit_ptr"], 1)
        setreg(R.D0, 0x1000)


# dos: process creation + Delay
def d_createnewproc(op, pc):
    tags = reg(R.D1)
    seen = {}
    while mem.r32(tags):
        seen[mem.r32(tags)] = mem.r32(tags + 4)
        tags += 8
    P["entry"] = seen.get(0x800003EB)
    P["name"] = cstr(seen[0x800003F4]) if 0x800003F4 in seen else None
    P["stack"] = seen.get(0x800003F3)
    P["created"] += 1
    setreg(R.D0, P["PROC"])


def d_delay(op, pc):
    check(all(v == 0 for v in SEM.values()), "no semaphore held across Delay")
    log["delays"] = log.get("delays", 0) + 1


# dos (python-side files)
files = {}
handles = {}


def d_open(op, pc):
    name, mode = cstr(reg(R.D1)), reg(R.D2)
    if mode == 1005:
        if name not in files:
            setreg(R.D0, 0)
            return
        handles[len(handles) + 1] = [name, 0, False]
    else:
        files[name] = b""
        handles[len(handles) + 1] = [name, 0, True]
    setreg(R.D0, len(handles))


def d_close(op, pc):
    pass


def d_read(op, pc):
    h, buf, ln = handles[reg(R.D1)], reg(R.D2), reg(R.D3)
    data = files[h[0]][h[1]:h[1] + ln]
    mem.w_block(buf, data)
    h[1] += len(data)
    setreg(R.D0, len(data))


def d_write(op, pc):
    h, buf, ln = handles[reg(R.D1)], reg(R.D2), reg(R.D3)
    files[h[0]] += bytes(mem.r_block(buf, ln))
    setreg(R.D0, ln)


# graphics -> framebuffer of pen numbers
class Gfx:
    def __init__(self):
        self.w = self.h = 0
        self.fb = None
        self.apen = self.bpen = 0
        self.drmd = 1
        self.px = self.py = 0
        self.font = 0
        self.calls = 0

    def reset(self, w, h):
        self.w, self.h = w, h
        self.fb = bytearray([0xFF]) * (w * h)


g = Gfx()


def g_pen_a(op, pc):
    g.apen = reg(R.D0) & 0xFF


def g_pen_b(op, pc):
    g.bpen = reg(R.D0) & 0xFF


def g_drmd(op, pc):
    g.drmd = reg(R.D0) & 0xFF


def g_font(op, pc):
    check(reg(R.A1) == RP, "SetFont rp in A1")
    g.font = reg(R.A0)


def g_move(op, pc):
    check(reg(R.A1) == RP, "Move rp in A1")
    g.px, g.py = reg(R.D0), reg(R.D1)


def put(x, y, v):
    if not (0 <= x < g.w and 0 <= y < g.h):
        check(False, "pixel (%d,%d) inside window" % (x, y))
    else:
        i = y * g.w + x
        g.fb[i] = (g.fb[i] ^ 7) if g.drmd == 2 and g.fb[i] != 0xFF else (g.fb[i] if g.drmd == 2 else v)


def g_rect(op, pc):
    check(reg(R.A1) == RP, "RectFill rp in A1")
    x0, y0, x1, y1 = reg(R.D0), reg(R.D1), reg(R.D2), reg(R.D3)
    g.calls += 1
    for y in range(y0, y1 + 1):
        for x in range(x0, x1 + 1):
            put(x, y, g.apen)


def g_text(op, pc):
    check(reg(R.A1) == RP, "Text rp in A1")
    s, n = reg(R.A0), reg(R.D0)
    check(g.font == FONT, "font set before Text")
    ysize, xsize, base = mem.r16(FONT + 20), mem.r16(FONT + 24), mem.r16(FONT + 26)
    for k in range(n):
        ch = mem.r8(s + k)
        for yy in range(ysize):
            for xx in range(xsize):
                on = glyph_pix(ch, xx, yy)
                put(g.px + xx, g.py - base + yy, g.apen if on else g.bpen)
        g.px += xsize


# keymap
RAW = {0x20: b"a", 0x44: b"\r", 0x4C: b"\x9bA", 0x4D: b"\x9bB", 0x4E: b"\x9bC", 0x4F: b"\x9bD",
       0x01: b"1", 0x5E: b"\x9b?~", 0x41: b"\x08"}


def k_map(op, pc):
    ev = reg(R.A0)
    check(0x100000 > ev >= 0x1000 and ev % 2 == 0, "MapRawKey event pointer in A0 is sane/even (%#x)" % ev)
    check(mem.r8(ev + 4) == 1, "ie_Class RAWKEY")
    check(reg(R.D1) >= 8, "MapRawKey buffer length in D1 (%d)" % reg(R.D1))
    code = mem.r16(ev + 6)
    out = RAW.get(code, b"")
    mem.w_block(reg(R.A1), out)
    setreg(R.D0, len(out))


fake_lib(EXEC, {552: x_open, 414: x_close, 198: x_alloc, 210: x_free, 252: x_remove,
                666: x_createport, 672: x_deleteport, 654: x_createio, 660: x_deleteio,
                444: x_opendev, 450: x_closedev, 462: x_sendio, 480: x_abortio, 474: x_waitio, 372: x_getmsg,
                558: x_initsem, 564: x_obtain, 570: x_release, 324: x_signal, 318: x_wait})
fake_lib(DOS, {30: d_open, 36: d_close, 42: d_read, 48: d_write, 498: d_createnewproc, 198: d_delay})
PAL = {"cm": 0x65800, "scr": 0x65000, "rgb": {}, "calls": 0}


def g_getrgb4(op, pc):
    check(reg(R.A0) == PAL["cm"], "GetRGB4 gets the screen's ColorMap in A0")
    PAL["calls"] += 1
    setreg(R.D0, PAL["rgb"].get(reg(R.D0), 0xFFFFFFFF))


fake_lib(GFX, {582: g_getrgb4, 240: g_move, 60: g_text, 342: g_pen_a, 348: g_pen_b, 354: g_drmd, 66: g_font, 306: g_rect})
fake_lib(KEY, {42: k_map})
mem.w32(4, EXEC)

# ---------------------------------------------------------------- the font
# glyph pixel function shared with test/host_dump.c
def glyph_pix(ch, x, y):
    if ch < 32 or ch > 255:
        ch = 256
    return ((ch * 7 + x * 3 + y * 5) % 3) == 0


LO, HI = 32, 255
nch = HI - LO + 2          # +1 default glyph
modulo = nch
for y in range(8):
    row = bytearray()
    for idx in range(nch):
        ch = LO + idx if idx < nch - 1 else 256
        b = 0
        for x in range(8):
            if glyph_pix(ch, x, y):
                b |= 0x80 >> x
        row.append(b)
    mem.w_block(FONTDATA + y * modulo, bytes(row))
for idx in range(nch):
    mem.w32(FONTLOC + idx * 4, ((idx * 8) << 16) | 8)
mem.w16(FONT + 20, 8)      # ysize
mem.w16(FONT + 24, 8)      # xsize
mem.w16(FONT + 26, 6)      # baseline
mem.w8(FONT + 32, LO)
mem.w8(FONT + 33, HI)
mem.w32(FONT + 34, FONTDATA)
mem.w16(FONT + 38, modulo)
mem.w32(FONT + 40, FONTLOC)

# ---------------------------------------------------------------- calling convention harness
SENT = {R.D2: 0xD2D2D2D2, R.D3: 0xD3D3D3D3, R.D4: 0xD4D4D4D4, R.D5: 0xD5D5D5D5, R.D6: 0xD6D6D6D6,
        R.D7: 0xD7D7D7D7, R.A2: 0xA2A2A2A2, R.A3: 0xA3A3A3A3, R.A4: 0xA4A4A4A4, R.A5: 0xA5A5A5A5}


def call(addr, **regs):
    """Run code at addr like a library call; verify ABI preservation."""
    sp = STACK - 4
    mem.w32(sp, ENDTRAP)
    cpu.w_sp(sp)
    cpu.w_pc(addr)
    for r, v in SENT.items():
        setreg(r, v)
    setreg(R.A6, regs.pop("a6", 0xA6A6A6A6))
    a6 = reg(R.A6)
    for k, v in regs.items():
        setreg(getattr(R, k.upper()), v)
    for _ in range(400):
        res = mc.execute(200000)
        CYC[0] += res.cycles
        if res.result is END or str(res.result).find("done") >= 0:
            break
    else:
        raise RuntimeError("call did not return")
    for r, v in SENT.items():
        if r in [getattr(R, k.upper()) for k in regs]:
            continue
        check(reg(r) == v, "register %s preserved at %#x (got %#x)" % (r, addr, reg(r)))
    check(reg(R.A6) == a6, "A6 preserved")
    check(cpu.r_sp() == STACK, "stack balanced after call at %#x (sp=%#x)" % (addr, cpu.r_sp()))
    return reg(R.D0)


# ---------------------------------------------------------------- load the library
print("== loading", LIB)
bf = BinFmt()
img = bf.load_image(LIB)
check(img is not None, "amitools can parse the hunk file")
rel = Relocate(img)
sizes = rel.get_sizes()
print("   segments:", sizes)
datas = rel.relocate([CODE, BSS])
mem.w_block(CODE, bytes(datas[0]))
check(len(datas) == 2, "two hunks")

code = bytes(datas[0])
tag = None
for off in range(0, len(code) - 26, 2):
    if code[off:off + 2] == b"\x4a\xfc" and struct.unpack(">I", code[off + 2:off + 6])[0] == CODE + off:
        tag = off
        break
check(tag is not None, "RomTag found")
check(tag is not None and tag < 64, "RomTag near start of first hunk (offset %s)" % tag)
rt = struct.unpack(">HIIBBBbIII", code[tag:tag + 26])
flags, ver, typ, pri, name_p, id_p, init_p = rt[3], rt[4], rt[5], rt[6], rt[7], rt[8], rt[9]
check(flags & 0x80, "RTF_AUTOINIT")
check(typ == 9, "NT_LIBRARY")
check(cstr(name_p) == "xemviewdata.library", "rt_Name = " + cstr(name_p))
print("   romtag: v%d  name=%s  id=%r" % (ver, cstr(name_p), cstr(id_p)))

size, ftab, dtab, initfn = [mem.r32(init_p + 4 * i) for i in range(4)]
vecs = []
p = ftab
while mem.r32(p) != 0xFFFFFFFF:
    vecs.append(mem.r32(p))
    p += 4
check(len(vecs) == 4 + 18, "function table has 22 entries (%d)" % len(vecs))
for v in vecs:
    check(CODE <= v < CODE + len(code) and v % 2 == 0, "vector %#x inside code, even" % v)

# emulate MakeLibrary + InitResident
neg = (len(vecs) * 6 + 3) & ~3
raw = (heap_ptr[0] + 3) & ~3
heap_ptr[0] = raw + neg + size
mem.w_block(raw, bytes(neg + size))
BASE = raw + neg
for i, v in enumerate(vecs):
    mem.w16(BASE - 6 * (i + 1), 0x4EF9)
    mem.w32(BASE - 6 * (i + 1) + 2, v)
mem.w16(BASE + 16, neg)
mem.w16(BASE + 18, size)
SEGLIST = 0x00ABCDE0
r = call(initfn, d0=BASE, a0=SEGLIST, a6=EXEC)
check(r == BASE, "init returns library base")
check(mem.r8(BASE + 8) == 9, "ln_Type NT_LIBRARY")
check(cstr(mem.r32(BASE + 10)) == "xemviewdata.library", "ln_Name")
check(mem.r16(BASE + 20) == 4, "lib_Version 4 (%d)" % mem.r16(BASE + 20))
check(sorted(set(n for n in opened_libs)) == ["dos.library", "graphics.library", "keymap.library"],
      "init opened dos/graphics/keymap: %s" % opened_libs)
print("   idstring:", cstr(mem.r32(BASE + 24)).strip())

# standard vectors
check(call(BASE - 6, a6=BASE, d0=0) == BASE, "LibOpen returns base")
check(mem.r16(BASE + 32) == 1, "OpenCnt = 1")

V = {n: BASE - off for n, off in dict(
    Setup=0x1E, OpenConsole=0x24, CloseConsole=0x2A, Cleanup=0x30, Write=0x36, Signal=0x3C,
    HostMon=0x42, UserMon=0x48, Options=0x4E, ClearConsole=0x54, ResetConsole=0x5A,
    ResetTextStyles=0x60, ResetCharset=0x66, GetFreeMacroKeys=0x6C, MacroKeyFilter=0x72,
    Info=0x78, Preferences=0x7E, NewSize=0x84).items()}

# ---------------------------------------------------------------- XEM_IO
def build_window(bl, bt, bw, bh, br=4, bb=2):
    W, H = bl + bw + br, bt + bh + bb
    mem.w_block(WIN, bytes(0x80))
    mem.w16(WIN + 8, W)
    mem.w16(WIN + 10, H)
    mem.w32(WIN + 50, RP)
    mem.w8(WIN + 54, bl)
    mem.w8(WIN + 55, bt)
    mem.w8(WIN + 56, br)
    mem.w8(WIN + 57, bb)
    g.reset(W, H)
    return W, H


opt_script = {"fn": None}


def t_beep(op, pc):
    log["beeps"] += 1
    check(reg(R.D0) == 1, "beep ntimes in D0")


def t_options(op, pc):
    n, arr = reg(R.D0), reg(R.A0)
    opts = []
    for i in range(n):
        o = mem.r32(arr + 4 * i)
        opts.append(dict(desc=cstr(mem.r32(o)), typ=mem.r32(o + 4), val=mem.r32(o + 8), length=mem.r32(o + 12)))
    changed = opt_script["fn"](opts) if opt_script["fn"] else 0
    setreg(R.D0, changed)


def t_macro(op, pc):
    log["macro"].append(reg(R.A0))


def build_xio(depth=3):
    mem.w_block(XIO, bytes(0x80))
    mem.w32(XIO + 0, WIN)
    mem.w32(XIO + 4, FONT)
    mem.w32(XIO + 16, SIG)
    mem.w32(SIG, 0xFFFF)
    mem.w16(XIO + 20, depth)
    stub(XIO + 0x100, t_beep)
    stub(XIO + 0x110, t_options)
    stub(XIO + 0x120, t_macro)
    mem.w32(XIO + 24 + 28, XIO + 0x100)      # xem_tbeep    (field index 7 after sread..)
    mem.w32(XIO + 24 + 36, XIO + 0x110)      # xem_toptions
    mem.w32(XIO + 24 + 40, XIO + 0x120)      # xem_process_macrokeys


# field offsets in struct XEM_IO: sread@24 swrite@28 sflush@32 sbreak@36 squery@40 sstart@44
# sstop@48 tbeep@52 tgets@56 toptions@60 process_macrokeys@64
def build_xio_fixed(depth=3):
    build_xio(depth)
    mem.w32(XIO + 24 + 28, 0)
    mem.w32(XIO + 24 + 36, 0)
    mem.w32(XIO + 24 + 40, 0)
    mem.w32(XIO + 52, XIO + 0x100)
    mem.w32(XIO + 60, XIO + 0x110)
    mem.w32(XIO + 64, XIO + 0x120)


def xem(name, **regs):
    r = call(V[name], a6=BASE, **regs)
    check(all(v == 0 for v in SEM.values()), "all semaphores released after %s" % name)
    return r


def con_addr():
    return mem.r32(XIO + 8)


def run_flash_process(script, hook=None):
    """Run the flash process entry (as created by CreateNewProc) on the emulated CPU.
    script: what each Wait() wakes with ('fire' = timer completed); after it runs out: quit."""
    c = con_addr()
    mem.w32(c, 0); mem.w32(c + 4, 0); mem.w32(c + 8, 0)   # a freshly created process: quit/tdone/tstarted = 0
    P["script"], P["hook"], P["waits"] = list(script), hook, 0
    P["quit_ptr"] = c + 0               # struct Con: quit @0, tdone @4, tstarted @8
    check(P["entry"] is not None, "CreateNewProc gave an entry point")
    call(P["entry"])
    check(mem.r32(c + 4) == 1, "process set tdone before returning")
    check(mem.r32(c + 8) == 1, "process set tstarted")
    P["script"], P["hook"] = None, None


# ---------------------------------------------------------------- compare against the host engine
def host_fb(stream, bl, bt, bw, bh, toggles=0, scroll=0):
    path = os.path.join(HERE, "_stream.bin")
    open(path, "wb").write(stream)
    out = subprocess.run([HOSTDUMP, path, str(bl), str(bt), str(bw), str(bh), "1", str(toggles), str(scroll)],
                         capture_output=True, check=True).stdout
    W, H = struct.unpack(">HH", out[:4])
    return W, H, out[4:]


def feed(stream):
    bufp = HEAP + 0x200000
    for i in range(0, len(stream), 64):
        chunk = stream[i:i + 64]
        mem.w_block(bufp, chunk)
        xem("Write", a0=XIO, a1=bufp, d0=len(chunk))


def compare(stream, bl, bt, bw, bh, label, scroll=0):
    W, H = build_window(bl, bt, bw, bh)
    build_xio_fixed()
    check(xem("Setup", a0=XIO) != 0, label + ": Setup TRUE")
    check(mem.r32(XIO + 8) != 0, label + ": console allocated")
    check(xem("OpenConsole", a0=XIO) != 0, label + ": OpenConsole TRUE")
    if scroll:
        files["RAM:scroll.prefs"] = b"SCROLL=YES\n"
        pa = HEAP + 0x300500
        mem.w_block(pa, b"RAM:scroll.prefs\0")
        check(xem("Preferences", a0=XIO, a1=pa, d0=1) == 1, label + ": prefs SCROLL=YES")
    c0 = CYC[0]
    feed(stream)
    fb0 = bytes(g.fb)
    if os.environ.get("CYCLES"):
        print("   CYCLES %-55s %9d" % (label, CYC[0] - c0))
    hw, hh, hfb = host_fb(stream, bl, bt, bw, bh, 0, scroll)
    check((hw, hh) == (W, H), label + ": same dimensions")
    diffs = [i for i in range(W * H) if g.fb[i] != hfb[i]]
    check(not diffs, "%s: emulated library == host engine (%d differing pixels%s)" % (
        label, len(diffs), "" if not diffs else ", first at x=%d y=%d emu=%d host=%d" % (
            diffs[0] % W, diffs[0] // W, g.fb[diffs[0]], hfb[diffs[0]])))
    # flash: run the helper process through 3 timer events; each phase must match the host engine
    check(P["created"] >= 1 and P["entry"], label + ": OpenConsole created the flash process")
    T["sent"].clear()

    def hook(k):
        if k == 0:
            return
        hw, hh, hfb = host_fb(stream, bl, bt, bw, bh, k, scroll)
        diffs = [i for i in range(W * H) if g.fb[i] != hfb[i]]
        check(not diffs, "%s: flash phase %d == host engine (%d differing pixels)" % (label, k, len(diffs)))
    run_flash_process(["fire", "fire", "fire"], hook)
    check(T["sent"] == [750000, 250000, 750000, 250000], label + ": timer durations %s" % T["sent"])
    xem("CloseConsole", a0=XIO)
    xem("Cleanup", a0=XIO)
    return fb0


# ---------------------------------------------------------------- streams
ESC = b"\x1b"


def A(c):        # attribute code c as ESC + 0x40+c
    return ESC + bytes([0x40 + c])


def AT(row, col):
    return b"\x1f" + bytes([0x40 + row, 0x40 + col])


def page_demo():
    s = b"\x0c"
    s += A(4) + A(0x1D) + A(7) + A(0x0D) + b" XEM VIEWDATA TEST " + b"\r\n\n"
    s += AT(3, 1) + A(1) + b"RED " + A(2) + b"GREEN " + A(3) + b"YELLOW " + A(6) + b"CYAN " + A(5) + b"MAGENTA"
    s += AT(5, 1) + A(0x11)
    s += bytes(range(0x20, 0x40))
    s += AT(6, 1) + A(0x12) + bytes(range(0x60, 0x80))
    s += AT(7, 1) + A(0x13) + A(0x1A) + bytes(range(0x20, 0x40))
    s += AT(8, 1) + A(0x14) + A(0x1A) + bytes(range(0x60, 0x80))
    s += AT(10, 1) + A(0x17) + b"\x24" + A(0x1E) + b"\x2f" + A(1) + b"\x2a" + A(0x1F) + A(3) + b"held"
    s += AT(12, 1) + A(7) + b"Reveal: " + A(0x18) + b"concealed answer"
    s += AT(14, 1) + A(2) + A(0x0D) + b"Double" + A(0x0C) + b" single"
    s += AT(17, 1) + A(5) + b"Pound \x23 half \x5c quarter \x7b arrows \x5b\x5d\x5e"
    s += AT(19, 1) + A(6) + A(0x1C) + b"black bg " + A(4) + A(0x1D) + b" blue bg " + A(0x1C) + b" back"
    s += AT(22, 38) + b"WRAP" + b"\x07"
    s += AT(21, 5) + b"ZZZZZZZZ" + b"\x08\x08\x08\x18"
    s += b"\x1e\x14\x11"
    return s


def fuzz(seed, n):
    rnd = random.Random(seed)
    weights = [0x20] * 8 + [0x1B] * 4 + [0x1F] * 2
    out = bytearray()
    for _ in range(n):
        k = rnd.random()
        if k < 0.5:
            out.append(rnd.randrange(0x20, 0x80))
        elif k < 0.7:
            out += ESC + bytes([rnd.randrange(0x40, 0x60)])
        elif k < 0.78:
            out += AT(rnd.randrange(1, 26), rnd.randrange(1, 42))
        else:
            out.append(rnd.choice([rnd.randrange(0, 256), 0x0A, 0x0D, 0x08, 0x09, 0x0B, 0x0C, 0x18, 0x1E, 0x11, 0x14]))
    return bytes(out)


print("== rendering: emulated 68000 library vs host engine")
compare(b"", 4, 11, 320, 192, "empty page 8x8 cells")
compare(page_demo(), 4, 11, 320, 192, "demo page 8x8 cells (Text fast path)")
compare(page_demo(), 4, 11, 400, 264, "demo page 10x11 cells (scaled glyph path)")
compare(page_demo(), 3, 10, 641, 481, "demo page 16x20 cells + odd margins")
compare(page_demo(), 4, 11, 100, 60, "demo page 2x2 cells (tiny)")
compare(page_demo(), 4, 11, 30, 20, "too small -> inactive")
for seed in range(6):
    compare(fuzz(seed, 2500), 4, 11, 320, 192, "fuzz seed %d @8x8" % seed)
compare(open(os.path.join(HERE, "test_page.bin"), "rb").read(), 4, 11, 320, 192, "built-in test page")
# BBS-style scrolling text: 60 lines of mixed text with colours and a double-height row
bbs = b"\x0c" + b"".join(b"line %02d \x1b" % i + bytes([0x41 + i % 7]) + b" some coloured text that is quite long to wrap\r\n" for i in range(60))
bbs += b"\x1b\x4d" + b"double\r\n" * 3 + b"prompt: "
compare(bbs, 4, 11, 320, 192, "BBS text with Scroll on (60 lines)", scroll=1)
compare(bbs, 4, 11, 320, 192, "BBS text with Scroll off (wraps to the top)")
compare(page_demo(), 4, 11, 320, 192, "demo page, latin-1 charset")
compare(page_demo(), 4, 11, 400, 264, "demo page 10x11 cells (scaled)")
for seed in range(10, 13):
    compare(fuzz(seed, 2500), 5, 12, 360, 252, "fuzz seed %d @9x10" % seed)

# ---------------------------------------------------------------- behaviour tests
print("== behaviour")
build_window(4, 11, 320, 192)
build_xio_fixed()
xem("Setup", a0=XIO)
xem("OpenConsole", a0=XIO)

pos = xem("Info", a0=XIO, d0=1)
check(pos == (1 << 16) + 1, "Info cursor position home = 1,1 (%#x)" % pos)
check(xem("Info", a0=XIO, d0=2) == (40 << 16) + 24, "Info dimensions 40x24")
check(xem("Info", a0=XIO, d0=99) == 0xFFFFFFFF, "Info unknown type = -1")
feed(AT(5, 7) + b"x")
pos = xem("Info", a0=XIO, d0=1)
check(pos == (5 << 16) + 8, "Info after US 5,7 + char = 5,8 (%#x)" % pos)

# bell
b0 = log["beeps"]
feed(b"\x07")
check(log["beeps"] == b0 + 1, "BEL calls xem_tbeep once")

# HostMon strips ESC pairs
src, dst, hd = HEAP + 0x300000, HEAP + 0x300100, HEAP + 0x300200
data = b"AB" + ESC + b"A" + b"CD" + ESC
mem.w_block(src, data)
mem.w32(hd, src)
mem.w32(hd + 4, dst)
mem.w16(hd + 8, 0)
mem.w16(hd + 10, 0)
n = xem("HostMon", a0=XIO, a1=hd, d0=len(data))
check(n == 4 and bytes(mem.r_block(dst, 4)) == b"ABCD", "HostMon strips ESC pairs: %r" % bytes(mem.r_block(dst, n)))
check(mem.r16(hd + 8) != 0, "HostMon remembers trailing ESC (InESC)")
mem.w32(hd, src)
mem.w_block(src, b"Z")
n = xem("HostMon", a0=XIO, a1=hd, d0=1)
check(n == 0, "HostMon continues ESC state across calls")

# keyboard
def key(code, qual=0, up=False):
    mem.w_block(IMSG, bytes(40))
    mem.w16(IMSG + 24, code | (0x80 if up else 0))
    mem.w16(IMSG + 26, qual)
    mem.w32(IMSG + 28, 0)
    out = HEAP + 0x300300
    mem.w_block(out, bytes(16))
    n = xem("UserMon", a0=XIO, a1=out, d0=8, a2=IMSG)
    return bytes(mem.r_block(out, n))


check(key(0x20) == b"a", "key 'a' passes through")
check(key(0x44) == b"\r", "Return passes through")
check(key(0x4C) == b"\x0b", "cursor up -> 0x0B")
check(key(0x4D) == b"\x0a", "cursor down -> 0x0A")
check(key(0x4E) == b"\x09", "cursor right -> 0x09")
check(key(0x4F) == b"\x08", "cursor left -> 0x08")
check(key(0x5E) == b"", "other CSI keys swallowed")
check(key(0x20, up=True) == b"", "key-up ignored")
check(key(0x7F) == b"", "unmapped key yields nothing")

# HELP toggles reveal
feed(b"\x0c" + AT(2, 1) + A(0x18) + b"HIDDEN")
hidden_fb = bytes(g.fb)
key(0x5F)
check(bytes(g.fb) != hidden_fb, "HELP reveals concealed text (screen changed)")
key(0x5F)
check(bytes(g.fb) == hidden_fb, "HELP again hides it (screen identical)")

# options dialog
def script(opts):
    check([o["desc"] for o in opts] == ["Viewdata options:", "Reveal....:", "Cursor....:", "Pens(0-7).:", "Flash:", "Scroll:", "Show test page:"],
          "option descriptions: %s" % [o["desc"] for o in opts])
    check([o["typ"] for o in opts] == [4, 1, 1, 3, 1, 1, 1], "option types")
    check(cstr(opts[1]["val"]) == "on" or cstr(opts[1]["val"]) == "off", "bool buffer is on/off")
    check(cstr(opts[3]["val"]) == "0,1,2,3,4,5,6,7", "pens default string: " + cstr(opts[3]["val"]))
    mem.w_block(opts[1]["val"], b"off\0")
    mem.w_block(opts[3]["val"], b"0,7,6,5,4,3,2,1\0")
    return (1 << 1) | (1 << 3)


opt_script["fn"] = script
feed(b"\x0c" + A(1) + b"R")             # red text -> pen 1
before = bytes(g.fb)
check(xem("Options", a0=XIO) != 0, "Options returns TRUE")
check(bytes(g.fb) != before, "pen remap repaints the screen")
opt_script["fn"] = None


# preferences
def put_cstr(addr, text):
    mem.w_block(addr, text.encode("latin-1") + b"\0")
    return addr


PF = HEAP + 0x300400
put_cstr(PF, "RAM:test.prefs")


def read_options():
    state = {}

    def sc(opts):
        state["rev"] = cstr(opts[1]["val"])
        state["cur"] = cstr(opts[2]["val"])
        state["pens"] = cstr(opts[3]["val"])
        state["fl"] = cstr(opts[4]["val"])
        state["sc"] = cstr(opts[5]["val"])
        return 0
    opt_script["fn"] = sc
    xem("Options", a0=XIO)
    opt_script["fn"] = None
    return state


def set_options(rev, cur, pens, fl="on", sc="off"):
    def apply_opts(opts):
        mem.w_block(opts[1]["val"], rev.encode() + b"\0")
        mem.w_block(opts[2]["val"], cur.encode() + b"\0")
        mem.w_block(opts[3]["val"], pens.encode() + b"\0")
        mem.w_block(opts[4]["val"], fl.encode() + b"\0")
        mem.w_block(opts[5]["val"], sc.encode() + b"\0")
        mem.w_block(opts[6]["val"], b"off\0")
        return 0b111110
    opt_script["fn"] = apply_opts
    xem("Options", a0=XIO)
    opt_script["fn"] = None


check(xem("Preferences", a0=XIO, a1=PF, d0=0) == 1, "prefs RESET returns TRUE")
st = read_options()
check(st == dict(rev="off", cur="on", pens="0,1,2,3,4,5,6,7", fl="on", sc="off"), "RESET restores defaults: %s" % st)

set_options("on", "off", "0,7,6,5,4,3,2,1")
st = read_options()
check(st == dict(rev="on", cur="off", pens="0,7,6,5,4,3,2,1", fl="on", sc="off"), "Options applied: %s" % st)
check(xem("Preferences", a0=XIO, a1=PF, d0=2) == 1, "prefs SAVE returns TRUE")
check(files.get("RAM:test.prefs") == b"REVEAL=YES CURSOR=NO PENS=0,7,6,5,4,3,2,1 FLASH=YES SCROLL=NO\n",
      "prefs file: %r" % files.get("RAM:test.prefs"))
xem("Preferences", a0=XIO, a1=PF, d0=0)
check(read_options()["pens"] == "0,1,2,3,4,5,6,7", "reset again")
check(xem("Preferences", a0=XIO, a1=PF, d0=1) == 1, "prefs LOAD returns TRUE")
st = read_options()
check(st == dict(rev="on", cur="off", pens="0,7,6,5,4,3,2,1", fl="on", sc="off"), "LOAD restores saved state: %s" % st)
files["RAM:foreign.prefs"] = b"HSCROLL=3 VSCROLL=2 NEWLINE=ON REVEAL=NO\n"
put_cstr(PF + 0x40, "RAM:foreign.prefs")
check(xem("Preferences", a0=XIO, a1=PF + 0x40, d0=1) == 1, "foreign prefs (other viewdata XEM keywords) accepted")
st = read_options()
check(st["rev"] == "off" and st["pens"] == "0,7,6,5,4,3,2,1", "foreign prefs: unknown keys ignored, known applied: %s" % st)
put_cstr(PF + 0x80, "RAM:nonexistent")
check(xem("Preferences", a0=XIO, a1=PF + 0x80, d0=1) == 0, "LOAD of a missing file returns FALSE")
files["RAM:bad.prefs"] = b"PENS=1,2,3 REVEAL=maybe\n"
put_cstr(PF + 0xC0, "RAM:bad.prefs")
xem("Preferences", a0=XIO, a1=PF + 0xC0, d0=1)
check(read_options()["pens"] == "0,7,6,5,4,3,2,1", "malformed PENS (not 8 values) ignored")
xem("Preferences", a0=XIO, a1=PF, d0=0)

# ---- pens follow the screen palette (4.8) ----
def pens_for(rgb, depth=3, with_screen=True):
    """open a console on a fake screen with this palette; return the pen map"""
    PAL["rgb"] = rgb
    build_window(4, 11, 320, 192)
    mem.w_block(PAL["scr"], bytes(0x80))
    mem.w32(PAL["scr"] + 48, PAL["cm"])
    mem.w32(WIN + 46, PAL["scr"] if with_screen else 0)
    build_xio(depth)
    xem("Setup", a0=XIO)
    xem("OpenConsole", a0=XIO)
    pens = read_options()["pens"]
    xem("CloseConsole", a0=XIO)
    return pens

ideal = {i: ((15 if i & 1 else 0) << 8) | ((15 if i & 2 else 0) << 4) | (15 if i & 4 else 0) for i in range(8)}
check(pens_for(ideal) == "0,1,2,3,4,5,6,7", "ideal palette -> identity pens (%s)" % pens_for(ideal))
wb = {0: 0x999, 1: 0x000, 2: 0xFFF, 3: 0x36A, 4: 0x777, 5: 0xBBB, 6: 0xA99, 7: 0xFA9}


def nearest(rgb):
    out = []
    for i in range(8):
        t = ((i & 1) * 15, ((i >> 1) & 1) * 15, ((i >> 2) & 1) * 15)
        best = min(rgb, key=lambda p: (((rgb[p] >> 8) & 15) - t[0]) ** 2 + (((rgb[p] >> 4) & 15) - t[1]) ** 2 + ((rgb[p] & 15) - t[2]) ** 2)
        out.append(best)
    return ",".join(map(str, out))


got = pens_for(wb)
check(got == nearest(wb), "Workbench-style palette: nearest pens (%s, expected %s)" % (got, nearest(wb)))
check(got.split(",")[0] == "1" and got.split(",")[7] == "2", "black -> pen 1, white -> pen 2 (not the salmon pen 7)")
check(pens_for({}) == "0,1,2,3,4,5,6,7", "unreadable palette -> default pens")
check(pens_for(wb, with_screen=False) == "0,1,2,3,4,5,6,7", "no screen -> default pens")
check(pens_for({0: 0x000, 1: 0xFFF}, depth=1) == "0,0,0,1,0,1,1,1", "1-bit screen: nearest of the two pens")
build_window(4, 11, 320, 192)
build_xio(3)
xem("Setup", a0=XIO)
xem("OpenConsole", a0=XIO)

# macro keys
LISTP, N1, N2 = HEAP + 0x310000, HEAP + 0x310100, HEAP + 0x310200
mem.w32(LISTP, N1)
mem.w32(LISTP + 4, 0)
mem.w32(LISTP + 8, N2)
for node, succ, qual, typ, code in ((N1, N2, 0, 2, 0x20), (N2, LISTP + 4, 1, 3, 0x61)):
    mem.w32(node, succ)
    mem.w16(node + 8, qual)
    mem.w8(node + 10, typ)
    mem.w8(node + 11, code)
check(xem("MacroKeyFilter", a0=XIO, a1=LISTP) == 1, "MacroKeyFilter accepted")
check(key(0x20) == b"" and log["macro"][-1:] == [N1], "RAWKEY macro triggers, no character sent")
check(key(0x20, qual=1) == b"" and log["macro"][-1:] == [N2], "COOKED shift macro triggers")
check(key(0x20, qual=0x08) == b"a", "no macro for ctrl+a: character passes")
check(xem("GetFreeMacroKeys", a0=XIO, d0=0) == 1023, "GetFreeMacroKeys")
check(xem("ResetTextStyles", a0=XIO) == 0 and xem("ResetCharset", a0=XIO) == 0, "ResetTextStyles/Charset return FALSE")
check(xem("Signal", a0=XIO, d0=1) == 1, "Signal returns TRUE")


# ---- flash (helper process)
check(P["created"] >= 1 and P["name"] == "xemviewdata flash" and P["stack"] >= 4096,
      "OpenConsole created the flash process (%s, stack %s)" % (P["name"], P["stack"]))
feed(b"\x0c" + AT(3, 2) + A(1) + A(8) + b"FLASHY" + A(9) + b" steady" + AT(6, 0) + A(0x0D) + A(2) + b"Big" + A(8) + b"Blink")
vis = bytes(g.fb)
states = {}


def hook(k):
    states[k] = bytes(g.fb)


T["sent"].clear()
run_flash_process(["fire", "fire", "fire", "fire"], hook)
check(states[0] == vis, "before any timer event the page is visible")
check(states[1] != vis and states[2] == vis and states[3] != vis and states[4] == vis,
      "flash alternates hidden/visible on each timer event")
check(states[1] == states[3], "both hidden phases identical")
check(T["sent"] == [750000, 250000, 750000, 250000, 750000], "timer durations 750/250 ms: %s" % T["sent"])
# the process is stopped and restarted by CloseConsole/OpenConsole
closed0 = T["closed"]
created = P["created"]
xem("CloseConsole", a0=XIO)
xem("OpenConsole", a0=XIO)
check(P["created"] == created + 1, "OpenConsole starts a fresh flash process")
run_flash_process(["fire"])

# Flash option off: no new process; on: new process
created = P["created"]
set_options("off", "on", "0,1,2,3,4,5,6,7", "off")
check(read_options()["fl"] == "off", "Flash option reads back off")
xem("CloseConsole", a0=XIO)
xem("OpenConsole", a0=XIO)
check(P["created"] == created, "OpenConsole with flash off creates no process")
set_options("off", "on", "0,1,2,3,4,5,6,7", "on")
check(P["created"] == created + 1, "Flash=on creates the process")
# stopping: CloseConsole signals CTRL_C and waits for tdone (the process exited above? run it first)
run_flash_process([])                             # process body sees quit immediately and exits
sig0, delays0 = P["signalled"], log.get("delays", 0)
xem("CloseConsole", a0=XIO)
check(P["signalled"] == sig0 + 1, "CloseConsole signals the process to quit")
xem("OpenConsole", a0=XIO)
# prefs FLASH=NO / YES
files["RAM:fl.prefs"] = b"FLASH=NO\n"
put_cstr_early = HEAP + 0x300600
mem.w_block(put_cstr_early, b"RAM:fl.prefs\0")
run_flash_process([])
c0 = P["created"]
xem("Preferences", a0=XIO, a1=put_cstr_early, d0=1)
check(P["signalled"] >= sig0 + 2 and P["created"] == c0, "prefs FLASH=NO stops the process")
files["RAM:fl.prefs"] = b"FLASH=YES\n"
xem("Preferences", a0=XIO, a1=put_cstr_early, d0=1)
check(P["created"] == c0 + 1, "prefs FLASH=YES starts it again")
run_flash_process([])
# keys of earlier versions (TELETEXT=, DEBUG=) are accepted and ignored: no log file, no change
files["RAM:old.prefs"] = b"TELETEXT=YES DEBUG=YES\n"
mem.w_block(put_cstr_early + 0x40, b"RAM:old.prefs\0")
files.pop("RAM:xemviewdata.log", None)
before = read_options()
check(xem("Preferences", a0=XIO, a1=put_cstr_early + 0x40, d0=1) == 1, "prefs with old TELETEXT/DEBUG keys load")
run_flash_process(["fire", "fire"])
check(read_options() == before and "RAM:xemviewdata.log" not in files, "old TELETEXT/DEBUG keys ignored, no log written")

# built-in test page (Options -> Show test page): flash must be on the page and actually flash
def settp(opts):
    mem.w_block(opts[6]["val"], b"on\0")
    return 1 << 6
opt_script["fn"] = settp
xem("Options", a0=XIO)
opt_script["fn"] = None
tp_vis = bytes(g.fb)
tp_states = {}
run_flash_process(["fire", "fire"], lambda k: tp_states.__setitem__(k, bytes(g.fb)))
check(tp_states[1] != tp_vis and tp_states[2] == tp_vis, "test page: flashing text flashes (hidden then visible)")
hw, hh, hfb = host_fb(open(os.path.join(HERE, "test_page.bin"), "rb").read(), 4, 11, 320, 192)
check(tp_vis == bytes(hfb), "test page from Options == the same stream sent through Write")

# host without xem_signal (DCTelnet leaves it NULL): the library must never touch the pointer
mem.w32(0, 0xDEADBEEF)
mem.w32(XIO + 16, 0)
xem("CloseConsole", a0=XIO)
xem("Cleanup", a0=XIO)
build_window(4, 11, 320, 192)
build_xio_fixed()
mem.w32(XIO + 16, 0)
check(xem("Setup", a0=XIO) != 0, "Setup with xem_signal == NULL")
check(xem("OpenConsole", a0=XIO) != 0, "OpenConsole with xem_signal == NULL")
feed(b"hello" + A(8) + b"x")
run_flash_process(["fire"])
xem("CloseConsole", a0=XIO)
xem("Cleanup", a0=XIO)
check(mem.r32(0) == 0xDEADBEEF, "address 0 untouched when xem_signal is NULL")
# restore the console for the remaining tests
build_window(4, 11, 320, 192)
build_xio_fixed()
xem("Setup", a0=XIO)
xem("OpenConsole", a0=XIO)

# resize
feed(page_demo())
W, H = build_window(4, 11, 400, 264)
frame = HEAP + 0x320000
for i, v in enumerate((4, 11, 400, 264)):
    mem.w16(frame + 2 * i, v)
xem("NewSize", a0=XIO, a1=frame)
hw, hh, hfb = host_fb(page_demo(), 4, 11, 400, 264)
diffs = [i for i in range(W * H) if g.fb[i] != hfb[i]]
check(not diffs, "NewSize repaints identically to a fresh render at the new size (%d diffs)" % len(diffs))
W, H = build_window(4, 11, 320, 192)
xem("NewSize", a0=XIO, a1=0)           # NULL frame -> use window inner area
hw, hh, hfb = host_fb(page_demo(), 4, 11, 320, 192)
diffs = [i for i in range(W * H) if g.fb[i] != hfb[i]]
check(not diffs, "NewSize(NULL) uses the window inner area (%d diffs)" % len(diffs))

# clear / reset
xem("ClearConsole", a0=XIO)
hw, hh, hfb = host_fb(b"", 4, 11, 320, 192)
check(bytes(g.fb) == hfb, "ClearConsole gives a blank page with the cursor at home")
feed(page_demo())
xem("ResetConsole", a0=XIO)
check(bytes(g.fb) == hfb, "ResetConsole gives a blank page")

# close / cleanup
run_flash_process([])                      # the helper process notices the quit request and exits
xem("CloseConsole", a0=XIO)
snap = bytes(g.fb)
feed(b"after close")
check(bytes(g.fb) == snap, "Write after CloseConsole draws nothing")
frees0 = len(log["frees"])
xem("Cleanup", a0=XIO)
check(mem.r32(XIO + 8) == 0, "Cleanup clears xem_console")
check(len(log["frees"]) == frees0 + 1, "Cleanup frees the console")

# a helper process that never exits: CloseConsole gives up after a timeout and Cleanup must not free the Con
build_window(4, 11, 320, 192)
build_xio_fixed()
xem("Setup", a0=XIO)
xem("OpenConsole", a0=XIO)
d0 = log.get("delays", 0)
frees0 = len(log["frees"])
xem("CloseConsole", a0=XIO)
check(log.get("delays", 0) - d0 >= 250, "CloseConsole waited for the stuck helper (timeout)")
xem("Cleanup", a0=XIO)
check(len(log["frees"]) == frees0, "Cleanup does not free a Con the helper may still use")

# library close / expunge protocol
check(mem.r16(BASE + 32) == 1, "OpenCnt still 1")
check(call(BASE - 18, a6=BASE) == 0, "Expunge while open returns 0")
check(mem.r8(BASE + 14) & 8, "delayed-expunge flag set")
check(not log["removed"], "library not removed while open")
r = call(BASE - 12, a6=BASE)
check(r == SEGLIST, "last Close performs the delayed expunge and returns the seglist (%#x)" % r)
check(BASE in log["removed"], "library removed from the list")
check(log["frees"][-1] == (BASE - neg, neg + size), "library memory freed with the right size/address: %s" % (log["frees"][-1],))
check(sum(1 for n in opened_libs if n.startswith("close:")) == 3, "dos/graphics/keymap closed")

print()
print("%d checks, %d failures" % (checks, fails))
sys.exit(1 if fails else 0)
