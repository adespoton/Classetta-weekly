"""
PowerPC CFM import binding: synthesized stubs and by-name dispatch.

The PEF relocator writes, for each imported symbol, the address macrt
gives it here.  For a text (code) symbol that address is a routine
descriptor macrt lays out in guest memory — [code, TOC] — whose code
word is a one-instruction stub: ``sc``.  PowerPC CFM clients call
imports through descriptors (load the descriptor, take code + TOC from
it, ``bctrl``), so the stub is where execution lands with LR set and
the PowerPC calling convention in the registers (args r3-r10, result
r3).  The runner (_run_ppc) recognizes the stub's ``sc`` by address and
hands off to :func:`dispatch_import`, which calls a Python handler by
symbol name: Toolbox/OS routines delegate to the same Toolbox API the
68k glue uses, everything else is logged once and returns 0 so the
guest can keep going and say what it needs next.

For a data symbol the resolved value is a zeroed guest allocation.
Weak imports resolve like strong ones (a present stub returning 0)
rather than to 0: guests that test weak-import presence then call a
bench stub instead of branching around a feature they then miss.

One extra stub, the exit stub, is where LR points at entry: a main
that returns lands there and the run ends cleanly.

Set MACRT_PPC_TRACE=1 to log every import call (name + registers) to
stderr — the way to grow the handler table below from a guest's own
behavior.
"""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass, field

from ..pef import PefImportedSymbol

SC_INSTRUCTION = 0x44000002     # sc (system call), level 0

EXIT_NAME = "<main returned>"

log = __import__("logging").getLogger("macrt.ppc.imports")


@dataclass
class ImportInfo:
    """One bound import: where its stub/data sits and what it is."""

    index: int
    library: str
    name: str
    symbol_class: int
    weak: bool
    stub_addr: int | None = None        # text symbols: the sc stub
    descriptor_addr: int | None = None  # text symbols: [stub, toc]
    data_addr: int | None = None        # data symbols: zeroed storage

    @property
    def is_exit(self) -> bool:
        return self.name == EXIT_NAME


@dataclass
class ImportSpace:
    """The synthesized import region: resolved values for the
    relocator, the stub-address map for the runner, and the end of
    the region (where the stack area begins)."""

    values: list[int] = field(default_factory=list)
    stub_map: dict[int, ImportInfo] = field(default_factory=dict)
    exit_stub: int = 0
    trap_stub: int = 0
    end: int = 0


def _align16(value: int) -> int:
    return (value + 15) & ~15


def build_import_space(mem, symbols: list[PefImportedSymbol],
                       toc_base: int | None, start: int) -> ImportSpace:
    """Lay out stubs/descriptors/data for ``symbols`` at ``start`` in
    guest memory (``mem`` needs ``w32``).  Text symbols (class 2, or
    unknown class 0) get descriptor + stub; data symbols (class 1) get
    a zeroed 64-byte allocation.  Returns the resolved value per symbol
    in index order — the list the relocation program consumes."""
    space = ImportSpace()
    cursor = _align16(start)
    toc = toc_base or 0

    space.exit_stub = cursor
    mem.w32(cursor, SC_INSTRUCTION)
    space.stub_map[cursor] = ImportInfo(-1, "", EXIT_NAME, 2, False,
                                        stub_addr=cursor)
    cursor += 16
    # A bare ``blr``: handed out as the address of Toolbox traps a guest
    # asks about with GetTrapAddress/NGetTrapAddress, so a guest that
    # calls what it asked about simply returns.
    space.trap_stub = cursor
    mem.w32(cursor, 0x4E800020)          # blr
    cursor += 16

    for index, sym in enumerate(symbols):
        info = ImportInfo(index, sym.library, sym.name, sym.symbol_class,
                          sym.weak)
        if sym.symbol_class == 1:
            info.data_addr = cursor
            space.values.append(cursor)
            cursor += 64
        else:
            info.stub_addr = cursor
            info.descriptor_addr = cursor + 16
            mem.w32(cursor, SC_INSTRUCTION)
            mem.w32(info.descriptor_addr, cursor)
            mem.w32(info.descriptor_addr + 4, toc)
            space.stub_map[cursor] = info
            space.values.append(info.descriptor_addr)
            cursor += 32
        cursor = _align16(cursor)

    space.end = cursor
    return space


# =========================================================================
# By-name dispatch
# =========================================================================

def _arg(cpu, n: int) -> int:
    """PowerPC argument n (1-based: r3, r4, ...)."""
    return cpu.r(2 + n)


def _s16(value: int) -> int:
    value &= 0xFFFF
    return value - 0x10000 if value >= 0x8000 else value


def _s32(value: int) -> int:
    value &= 0xFFFFFFFF
    return value - 0x100000000 if value >= 0x80000000 else value


def _ostype(value: int) -> str:
    return struct.pack(">I", value & 0xFFFFFFFF).decode("mac_roman")


def _rect(t, cpu, n: int):
    return t.mem.r_rect(_arg(cpu, n))


def _pstr(t, cpu, n: int) -> str:
    p = _arg(cpu, n)
    return t.str255(p) if p else ""


def _window(t, cpu, n: int = 1):
    """The WindowRecord for the guest window pointer in argument n,
    or None."""
    addr = _arg(cpu, n)
    if not addr:
        return None
    for rec in t.process.windows:
        if rec.addr == addr:
            return rec
    return None


def _ptr(t, rec) -> int:
    return rec.addr if rec is not None else 0


def _handle_addr(rec) -> int:
    """Guest handle of a MenuInfo."""
    return rec.handle if rec is not None and hasattr(rec, "handle") else 0


# --- event / mouse / timing --------------------------------------------

def _tick_count(t, cpu):
    t.process.events.timed()
    # No 68k Machine ticker maintains lowmem Ticks in a PPC-only run.
    return t.tb.TickCount() & 0xFFFFFFFF


def _get_next_event(t, cpu):
    got, ev = t.tb.GetNextEvent(_arg(cpu, 1) & 0xFFFF)
    ev_p = _arg(cpu, 2)
    if ev_p:
        t.write_event(ev_p, ev)
    return 1 if got else 0


def _wait_next_event(t, cpu):
    got, ev = t.tb.WaitNextEvent(_arg(cpu, 1) & 0xFFFF, _arg(cpu, 3), None)
    ev_p = _arg(cpu, 2)
    if ev_p:
        t.write_event(ev_p, ev)
    return 1 if got else 0


def _event_avail(t, cpu):
    got, ev = t.process.events.peek(_arg(cpu, 1) & 0xFFFF, t.tb._next_update)
    ev_p = _arg(cpu, 2)
    if ev_p:
        t.write_event(ev_p, ev)
    return 1 if got else 0


def _get_mouse(t, cpu):
    p = _arg(cpu, 1)
    if p:
        t.set_point(p, t.tb.GetMouse())
    return 0


# --- windows -------------------------------------------------------------

def _new_window(t, cpu):
    # NewWindow(storage, bounds, title, visible, procID, behind, goAway,
    # refCon): the CFM argument order, as the 68k glue takes it.
    from ..m68k.glue_windows import NewWindow
    rec = NewWindow(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3),
                    bool(_arg(cpu, 4) & 0xFF), _s16(_arg(cpu, 5)),
                    _arg(cpu, 6), bool(_arg(cpu, 7) & 0xFF), _arg(cpu, 8))
    return _ptr(t, rec)


def _get_new_window(t, cpu):
    from ..m68k.glue_windows import GetNewWindow
    rec = GetNewWindow(t, _s16(_arg(cpu, 1)), _arg(cpu, 2), _arg(cpu, 3))
    return _ptr(t, rec)


def _window_call(t, cpu, method: str):
    rec = _window(t, cpu)
    if rec is not None:
        getattr(t.tb, method)(rec)
    return 0


def _front_window(t, cpu):
    return _ptr(t, t.tb.FrontWindow())


def _find_window(t, cpu):
    # FindWindow(pt, &window) -> part code; window pointer via arg 2.
    code, rec = t.tb.FindWindow(t.point(_arg(cpu, 1)))
    out = _arg(cpu, 2)
    if out:
        t.mem.w32(out, _ptr(t, rec))
    return code


def _set_w_title(t, cpu):
    rec = _window(t, cpu)
    if rec is not None:
        t.tb.SetWTitle(rec, _pstr(t, cpu, 2))
    return 0


def _get_w_title(t, cpu):
    rec = _window(t, cpu)
    title = t.tb.GetWTitle(rec) if rec is not None else ""
    out = _arg(cpu, 2)
    if out:
        t.mem.w8(out, len(title))
        t.mem.write(out + 1, title.encode("mac_roman", "replace"))
    return 0


def _set_w_refcon(t, cpu):
    rec = _window(t, cpu)
    if rec is not None:
        t.tb.SetWRefCon(rec, _arg(cpu, 2))
    return 0


def _get_w_refcon(t, cpu):
    rec = _window(t, cpu)
    return t.tb.GetWRefCon(rec) if rec is not None else 0


def _move_window(t, cpu):
    rec = _window(t, cpu)
    if rec is not None:
        t.tb.MoveWindow(rec, _s16(_arg(cpu, 2)), _s16(_arg(cpu, 3)),
                        bool(_arg(cpu, 4) & 0xFF))
    return 0


def _size_window(t, cpu):
    rec = _window(t, cpu)
    if rec is not None:
        t.tb.SizeWindow(rec, _s16(_arg(cpu, 2)), _s16(_arg(cpu, 3)),
                        bool(_arg(cpu, 4) & 0xFF))
    return 0


def _zoom_window(t, cpu):
    rec = _window(t, cpu)
    if rec is not None:
        t.tb.ZoomWindow(rec, _s16(_arg(cpu, 2)))
    return 0


# --- menus ---------------------------------------------------------------

def _new_menu(t, cpu):
    rec = t.tb.NewMenu(_s16(_arg(cpu, 1)), _pstr(t, cpu, 2))
    return _handle_addr(rec)


def _get_menu(t, cpu):
    rec = t.tb.GetMenu(_s16(_arg(cpu, 1)))
    return _handle_addr(rec)


def _insert_menu(t, cpu):
    handle = _arg(cpu, 1)
    rec = next((m for m in t.process.menus
                if getattr(m, "handle", None) == handle), None)
    if rec is None:
        rec = t.tb.GetMHandle(_s16(_arg(cpu, 2))) if _arg(cpu, 2) else None
    if rec is not None:
        t.tb.InsertMenu(rec, _s16(_arg(cpu, 2)))
    return 0


def _menu_by_id(t, cpu, n=1):
    want = _s16(_arg(cpu, n))
    for m in t.process.menus:
        if getattr(m, "menu_id", None) == want:
            return m
    return t.tb.GetMHandle(want)


def _get_m_handle(t, cpu):
    rec = t.tb.GetMHandle(_s16(_arg(cpu, 1)))
    return _handle_addr(rec)


def _menu_select(t, cpu):
    return t.tb.MenuSelect(t.point(_arg(cpu, 1))) & 0xFFFFFFFF


def _menu_key(t, cpu):
    return t.tb.MenuKey(_arg(cpu, 1) & 0xFF) & 0xFFFFFFFF


def _menu_item_string(t, cpu, setter: bool):
    rec = _menu_by_id(t, cpu, 1)
    item = _s16(_arg(cpu, 2))
    if setter:
        if rec is not None:
            t.tb.SetItem(rec, item, _pstr(t, cpu, 3))
        return 0
    text = t.tb.GetItem(rec, item) if rec is not None else ""
    out = _arg(cpu, 3)
    if out:
        t.mem.w8(out, len(text))
        t.mem.write(out + 1, text.encode("mac_roman", "replace"))
    return 0


def _count_m_items(t, cpu):
    rec = _menu_by_id(t, cpu)
    return t.tb.CountMItems(rec) if rec is not None else 0


# --- memory manager ------------------------------------------------------

def _heap(t):
    return t.process.heap


def _new_handle(t, cpu):
    return _heap(t).new_handle(_arg(cpu, 1) & 0xFFFFFFFF)


def _new_ptr(t, cpu):
    return _heap(t).new_ptr(_arg(cpu, 1) & 0xFFFFFFFF)


def _ptr_and_hand(t, cpu):
    # PtrAndHand(ptr, handle, size) -> OSErr: appends size bytes at ptr
    # to the end of the handle. Anarchie copies event-template bytes
    # this way and then calls through a pointer read from the handle;
    # with the copy missing it branched to address 4.
    from ..m68k.glue_os import PtrAndHand
    return PtrAndHand(t, _arg(cpu, 1), _arg(cpu, 2), _s32(_arg(cpu, 3))) & 0xFFFF


def _ptr_to_hand(t, cpu):
    # PtrToHand(ptr, handlePtr, size) -> OSErr: copies size bytes at
    # ptr into a new handle, stored through handlePtr.
    from ..m68k.glue_os import PtrToHand
    err, h = PtrToHand(t, _arg(cpu, 1), _s32(_arg(cpu, 3)))
    out = _arg(cpu, 2)
    if out:
        t.mem.w32(out, h)
    return err & 0xFFFF


def _get_dctl_entry(t, cpu):
    # GetDCtlEntry(refNum) -> DCtlHandle: InterfaceLib returns the unit
    # table's DCE handle (callers dereference it), nil when no driver
    # is installed there. MPEGSplit dereferences the result right after
    # installing its driver; returning 0 unconditionally faulted it.
    from ..toolbox import lowmem
    unit = ~_s16(_arg(cpu, 1))
    if unit < 0:
        return 0
    table = t.mem.r32(lowmem.UTableBase)
    if not table or unit >= t.mem.r16(lowmem.UnitNtryCnt):
        return 0
    return t.mem.r32(table + 4 * unit)


def _drvr_install(t, cpu):
    # DrvrInstall(driverHeaderHandle, refNum) -> OSErr: InterfaceLib
    # installs a fresh device control entry (system heap, unit table
    # at the given refNum, dRAMBased set) for the caller's driver
    # header; the caller fills the entry in afterwards through
    # GetDCtlEntry. MPEGSplit installs a ".console"-style driver this
    # way (refNum -28) from a 42-byte header PtrToHand copied for it.
    from ..toolbox import lowmem
    from ..m68k.glue_devices import DCE_SIZE, dCtlFlags, dCtlRefNum, dRAMBased
    refnum = _s16(_arg(cpu, 2))
    unit = ~refnum
    table = t.mem.r32(lowmem.UTableBase)
    if refnum >= 0 or not table or not (0 <= unit < t.mem.r16(lowmem.UnitNtryCnt)):
        return (-21) & 0xFFFF       # badUnitErr
    system = getattr(t, 'system', None)
    heap = system.sys_heap if system is not None else _heap(t)
    dh = heap.new_handle(DCE_SIZE, clear=True)
    if not dh:
        return (-108) & 0xFFFF      # memFullErr
    dce = t.mem.r32(dh)
    t.mem.w16(dce + dCtlFlags, t.mem.r16(dce + dCtlFlags) | dRAMBased)
    t.mem.w16(dce + dCtlRefNum, refnum & 0xFFFF)
    t.mem.w32(table + 4 * unit, dh)
    try:
        t.machine.drivers[unit] = t.process
    except AttributeError:
        pass
    return 0


def _dispose_handle(t, cpu):
    h = _arg(cpu, 1)
    if h:
        _heap(t).dispose_handle(h)
    return 0


def _dispose_ptr(t, cpu):
    p = _arg(cpu, 1)
    if p:
        _heap(t).dispose_ptr(p)
    return 0


def _get_handle_size(t, cpu):
    h = _arg(cpu, 1)
    return _heap(t).handle_size(h) if h else 0


def _get_ptr_size(t, cpu):
    p = _arg(cpu, 1)
    return _heap(t).ptr_size(p) if p else 0


def _set_handle_size(t, cpu):
    h = _arg(cpu, 1)
    if h:
        _heap(t).set_handle_size(h, _arg(cpu, 2) & 0xFFFFFFFF)
    return 0


def _set_ptr_size(t, cpu):
    p = _arg(cpu, 1)
    if p:
        _heap(t).set_ptr_size(p, _arg(cpu, 2) & 0xFFFFFFFF)
    return 0


def _hand_to(t, cpu):
    # HandTo(srcHandle, Handle*): copy src's block into a new handle
    # stored through the second argument.
    src, dst_p = _arg(cpu, 1), _arg(cpu, 2)
    if src and dst_p:
        heap = _heap(t)
        size = heap.handle_size(src)
        data = bytes(t.mem._b[heap.deref(src):heap.deref(src) + size])
        t.mem.w32(dst_p, heap.new_handle_with(data))
    return 0


def _hand_to_hand(t, cpu):
    # HandToHand(srcHandle, Handle*): like HandTo, keeping src's flags
    # as the Memory Manager copies them; the copy is what matters here.
    return _hand_to(t, cpu)


def _mem_error(t, cpu):
    from ..toolbox import lowmem
    return t.process.world.r16(lowmem.MemErr) & 0xFFFF


# --- resources -----------------------------------------------------------

def _get_resource(t, cpu):
    h = t.tb.GetResource(_ostype(_arg(cpu, 1)), _s16(_arg(cpu, 2)))
    if _trace_enabled():
        try:
            rm = t.process.resources
            chain = [m.refnum for m in rm.maps()]
            found = rm.peek(_ostype(_arg(cpu, 1)), _s16(_arg(cpu, 2)))
            heap = t.process.heap
            print(f"PPCRES {_ostype(_arg(cpu, 1))} {_s16(_arg(cpu, 2))} -> {h} "
                  f"err={rm.error} maps={chain} cur={rm.cur_map} "
                  f"peek={len(found) if found is not None else None} "
                  f"free={heap.free_bytes()} maxblock={heap.max_block()} "
                  f"heap=({heap.start:#x},{heap.end:#x},limit={heap.limit:#x})",
                  flush=True)
        except Exception:
            import traceback
            traceback.print_exc()
    return h


def _get_named_resource(t, cpu):
    return t.tb.GetNamedResource(_ostype(_arg(cpu, 1)), _pstr(t, cpu, 2))


def _release_resource(t, cpu):
    t.tb.ReleaseResource(_arg(cpu, 1))
    return 0


def _load_resource(t, cpu):
    t.tb.LoadResource(_arg(cpu, 1))
    return 0


def _size_resource(t, cpu):
    return t.tb.SizeResource(_arg(cpu, 1))


def _get_string(t, cpu):
    return t.tb.GetString(_s16(_arg(cpu, 1)))


def _get_ind_string(t, cpu):
    # PPC GetIndString(Str255 out, short listID, short index).
    text = t.tb.GetIndString(_s16(_arg(cpu, 2)), _s16(_arg(cpu, 3)))
    out = _arg(cpu, 1)
    if out:
        t.mem.w8(out, len(text))
        t.mem.write(out + 1, text.encode("mac_roman", "replace"))
    return 0


def _count_resources(t, cpu):
    return t.tb.CountResources(_ostype(_arg(cpu, 1)))


def _get_ind_resource(t, cpu):
    # GetIndResource/Get1IndResource return the handle in r3.
    return t.tb.GetIndResource(_ostype(_arg(cpu, 1)), _s16(_arg(cpu, 2)))


def _get_res_info(t, cpu):
    # GetResInfo(handle, &id, &type, name): id and type are out-params,
    # name is a Str255 buffer.
    rid, rtype, name = t.tb.GetResInfo(_arg(cpu, 1))
    if _arg(cpu, 2):
        t.mem.w16(_arg(cpu, 2), rid)
    if _arg(cpu, 3):
        t.mem.write(_arg(cpu, 3), bytes(rtype)[:4].ljust(4, b" "))
    out = _arg(cpu, 4)
    if out:
        t.mem.w8(out, len(name))
        t.mem.write(out + 1, name.encode("mac_roman", "replace"))
    return 0


# --- misc toolbox --------------------------------------------------------

def _exit_to_shell(t, cpu):
    return None     # stop the run, cleanly


def _sys_beep(t, cpu):
    t.tb.SysBeep(_arg(cpu, 1))
    return 0


def _delay(t, cpu):
    # Delay(ticksPtr): wait, and hand back the ticks waited.
    from ..m68k.glue_os import Delay as _glue_delay
    ticks = _arg(cpu, 1)
    waited = t.mem.r32(ticks) if ticks else 0
    _glue_delay(t, waited)
    if ticks:
        t.mem.w32(ticks, waited)
    return 0


def _gestalt(t, cpu):
    # Gestalt(selector, &response) -> OSErr, answered from the same
    # table the 68k glue uses.
    from ..m68k.glue_os import gestalt_table
    selector = _arg(cpu, 1) & 0xFFFFFFFF
    out = _arg(cpu, 2)
    value = gestalt_table(t).get(selector)
    if value is not None:
        if out:
            t.mem.w32(out, value & 0xFFFFFFFF)
        return 0
    if out:
        t.mem.w32(out, 0)
    return -5552    # gestaltUnknownErr


def _no_op(t, cpu):
    return 0


def _zero_handle_out(t, cpu):
    """Routines whose result is a handle written through arg1 (rare):
    leave a nil handle there."""
    out = _arg(cpu, 1)
    if out:
        t.mem.w32(out, 0)
    return 0


def _get_appl_limit(t, cpu):
    from ..toolbox import lowmem
    limit = t.process.world.r32(lowmem.ApplLimit)
    return limit if limit else _heap(t).limit


def _set_appl_limit(t, cpu):
    # As the 68k glue's SetApplLimit: a limit nearer CurStackBase than
    # DefltStack becomes the launch limit, so a guest computing its
    # limit from a stale stack base can't shrink its heap to nothing.
    from ..toolbox import lowmem
    proc = t.process
    p = _arg(cpu, 1) & t.mem.system.addr_mask
    cap = (proc.partition.stack_base - t.mem.r32(lowmem.DefltStack)) & ~3
    p = min(p, cap)
    proc.world.w32(lowmem.ApplLimit, p)
    _heap(t).set_limit(p)
    t.set_mem_err(0 if p >= _heap(t).end else -108)   # memFullErr
    return 0


def _max_appl_zone(t, cpu):
    from ..toolbox import lowmem
    limit = t.process.world.r32(lowmem.ApplLimit) or _heap(t).limit
    _heap(t).grow(limit)
    return 0


def _lm_get_cur_stack_base(t, cpu):
    from ..toolbox import lowmem
    base = t.process.world.r32(lowmem.CurStackBase)
    return base if base else t.process.partition.stack_base


def _get_zone(t, cpu):
    from ..toolbox import lowmem
    return t.process.world.r32(lowmem.TheZone) or _heap(t).start


def _info_scrap(t, cpu):
    # InfoScrap(ScrapStuff*): nil scrap, size 0 — an empty clipboard.
    p = _arg(cpu, 1)
    if p:
        t.mem.write(p, b"\x00" * 16)
    return 0


def _get_cursor(t, cpu):
    # GetCursor(id) -> CSpot handle: 68 zero bytes; guests that only
    # save/restore the cursor around their own work are unaffected.
    return _heap(t).new_handle(68, clear=True)


def _sys_environs(t, cpu):
    from ..m68k.glue_os import SysEnvirons
    return SysEnvirons(t, _arg(cpu, 1), _arg(cpu, 2)) & 0xFFFF


def _get_main_device(t, cpu):
    from ..toolbox import lowmem
    return t.mem.r32(lowmem.MainDevice)


def _get_date_time(t, cpu):
    import time
    p = _arg(cpu, 1)
    if p:
        t.mem.w32(p, (int(time.time()) + 2082844800) & 0xFFFFFFFF)
    return 0


def _get_trap_address(t, cpu):
    return t.process.ppc_trap_stub or 0


def _draw_string(t, cpu):
    from ..m68k.glue_quickdraw import DrawString
    DrawString(t, _arg(cpu, 1))
    return 0


def _set_pt(t, cpu):
    p = _arg(cpu, 1)
    if p:
        t.mem.w16(p, _s16(_arg(cpu, 3)))
        t.mem.w16(p + 2, _s16(_arg(cpu, 2)))
    return 0


def _get_keys(t, cpu):
    from ..m68k.glue_events import GetKeys
    if _arg(cpu, 1):
        GetKeys(t, _arg(cpu, 1))
    return 0


def _cur_res_file(t, cpu):
    return t.tb.CurResFile()


def _lm_get_cur_dir_store(t, cpu):
    from ..toolbox import lowmem
    return t.process.world.r32(lowmem.CurDirStore)


def _lm_set_cur_dir_store(t, cpu):
    from ..toolbox import lowmem
    t.process.world.w32(lowmem.CurDirStore, _arg(cpu, 1))
    return 0


def _open_res_file(t, cpu):
    # OpenResFile(Str255 *) -> short: the new file's refNum, -1 when the
    # file isn't found (t.tb sets the resource error either way).
    return t.tb.OpenResFile(_pstr(t, cpu, 1)) & 0xFFFF


def _set_entries(t, cpu):
    from ..m68k.glue_color import SetEntries
    SetEntries(t, _s16(_arg(cpu, 1)), _s16(_arg(cpu, 2)), _arg(cpu, 3))
    return 0


def _make_itable(t, cpu):
    from ..m68k.glue_color import MakeITable
    MakeITable(t, _arg(cpu, 1), _arg(cpu, 2), _s16(_arg(cpu, 3)))
    return 0


def _dynamic_symbol_addr(t, name):
    """A synthesized stub + descriptor for a symbol an app looks up at
    runtime (FindSymbol), allocated in the app heap and registered in
    the stub map, so calling through the descriptor runs the same
    by-name dispatch as a statically bound import."""
    stub_map = getattr(t.process, "ppc_stub_map", None)
    if stub_map is None:
        return 0
    cache = getattr(t.process, "ppc_dynamic_symbols", None)
    if cache is None:
        cache = t.process.ppc_dynamic_symbols = {}
    if name in cache:
        return cache[name]
    block = t.process.heap.new_ptr(32, clear=True)
    if not block:
        return 0
    stub_addr = block
    descriptor_addr = block + 16
    t.mem.w32(stub_addr, SC_INSTRUCTION)
    t.mem.w32(descriptor_addr, stub_addr)
    t.mem.w32(descriptor_addr + 4, t.process.ppc_toc_base or 0)
    stub_map[stub_addr] = ImportInfo(-2, "", name, 2, False,
                                     stub_addr=stub_addr,
                                     descriptor_addr=descriptor_addr)
    cache[name] = descriptor_addr
    return descriptor_addr


def _get_shared_library(t, cpu):
    # GetSharedLibrary(ConstStr255Param, long *connID, void **libPtr):
    # every library is the one we emulate, named by connID 1.  Only an
    # out-pointer landing in guest RAM is written through (some
    # callers leave a stale register where an out-pointer would be);
    # FindSymbol ignores the connID and resolves by name anyway.
    if _trace_enabled():
        print(f"PPCGETLIB {_pstr(t, cpu, 1)!r} r4={_arg(cpu, 2):#x} "
              f"r5={_arg(cpu, 3):#x}", flush=True)
    for n in (2, 3):
        out = _arg(cpu, n)
        if 0x1000 <= out < 0x1000000:
            t.mem.w32(out, 1)
    return 0


def _find_symbol(t, cpu):
    # FindSymbol(connID, ConstStr255Param, void **symbol): hand back a
    # descriptor for a synthesized stub of that name.
    name = _pstr(t, cpu, 2)
    if name.startswith('__') and name.lstrip('_') not in HANDLERS:
        # A data symbol (RealPlayer's __gSLMGlobal global struct):
        # only callable stubs can be synthesized, and a descriptor
        # read back as data faults worse than failing the lookup.
        return -43          # fnfErr
    addr = _dynamic_symbol_addr(t, name)
    out = _arg(cpu, 3)
    if out and addr:
        t.mem.w32(out, addr)
    if _trace_enabled():
        print(f"PPCFINDSYM {name!r} -> {addr:#x}", flush=True)
    return 0 if addr else -43          # fnfErr


def _param_text(t, cpu):
    from ..m68k.glue_dialogs import ParamText
    ParamText(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3), _arg(cpu, 4))
    return 0


def _stop_alert(t, cpu):
    from ..m68k.glue_dialogs import StopAlert
    return StopAlert(t, _s16(_arg(cpu, 1)), 0) & 0xFFFF
def _caution_alert(t, cpu):
    # CautionAlert(alertID, filterProc) -> OSErr
    from ..m68k.glue_dialogs import CautionAlert
    return CautionAlert(t, _s16(_arg(cpu, 1)), 0) & 0xFFFF


def _alert(t, cpu):
    # Alert(alertID, filterProc) -> short (item hit)
    from ..m68k.glue_dialogs import Alert
    return Alert(t, _s16(_arg(cpu, 1)), 0) & 0xFFFF


def _note_alert(t, cpu):
    from ..m68k.glue_dialogs import NoteAlert
    return NoteAlert(t, _s16(_arg(cpu, 1)), 0) & 0xFFFF


def _get_os_event(t, cpu):
    # GetOSEvent(mask, eventRecord *) -> Boolean
    from ..m68k.glue_os import GetOSEvent
    return 1 if GetOSEvent(t, _arg(cpu, 1), _arg(cpu, 2)) else 0

def _num_to_string(t, cpu):
    text = str(_s32(_arg(cpu, 1)))
    out = _arg(cpu, 2)
    if out:
        t.mem.w8(out, len(text))
        t.mem.write(out + 1, text.encode("mac_roman"))
    return 0


def _debug_str(t, cpu):
    p = _arg(cpu, 1)
    if p:
        log.warning("DebugStr: %s", t.str255(p))
    return 0


def _get_port(t, cpu):
    port = t.tb.GetPort()
    out = _arg(cpu, 1)
    if out:
        t.mem.w32(out, port.addr if port is not None else 0)
    return 0


def _set_port(t, cpu):
    addr = _arg(cpu, 1)
    port = t.system.port_at(addr) if addr else None
    t.tb.SetPort(port)
    return 0


def _new_routine_descriptor(t, cpu):
    # NewRoutineDescriptor(proc, creator, reserves, data, ...) -> UPP:
    # a 16-byte descriptor [code, toc, ISA=PPC, ...] in the heap.
    p = _heap(t).new_ptr(16, clear=True)
    if p:
        t.mem.w32(p, _arg(cpu, 1))
        t.mem.w32(p + 4, t.process.ppc_toc_base or 0)
        t.mem.w16(p + 8, 2)             # ISA: PowerPC
    return p


# --- parameter-block file calls -------------------------------------------
# The 68k glue has the catalog logic (_get_cat_info and friends take the
# Runner as t, which a PPC dispatch is too); these wrap it, returning the
# OSErr in r3 and leaving it in the block's ioResult as well.

def _pb_sync(t, cpu, fn):
    from ..toolbox.files import FileError
    pb = _arg(cpu, 1)
    if not pb:
        return -50                        # paramErr
    if _trace_enabled():
        try:
            np = t.mem.r32(pb + 18)
            nm = t.pstr(np) if np else None
        except Exception:
            nm = "<bad>"
        print(f"PPCPB pb={pb:#x} lr={cpu.lr:#x} vref={t.mem.r16s(pb + 22)} "
              f"fdiridx={t.mem.r16s(pb + 28)} dirid={t.mem.r32(pb + 48)} name={nm!r} "
              f"{t.mem.read(pb, 96).hex()}", flush=True)
    try:
        fn(pb)
        err = 0
    except FileError as e:
        err = e.code
    t.mem.w16(pb + 16, err & 0xFFFF)      # ioResult
    return err


def _pb_get_cat_info(t, cpu):
    from ..m68k.glue_files import _get_cat_info
    return _pb_sync(t, cpu, lambda pb: _get_cat_info(t, pb))


def _pb_set_cat_info(t, cpu):
    from ..m68k.glue_files import _set_cat_info
    return _pb_sync(t, cpu, lambda pb: _set_cat_info(t, pb))


def _pb_get_finfo(t, cpu, hfs):
    from ..m68k.glue_files import _get_finfo
    return _pb_sync(t, cpu, lambda pb: _get_finfo(t, pb, hfs))


def _pb_get_vinfo(t, cpu, hfs):
    from ..m68k.glue_files import _get_vinfo
    return _pb_sync(t, cpu, lambda pb: _get_vinfo(t, pb, hfs))


def _pb_open_wd(t, cpu):
    from ..m68k.glue_files import _open_wd
    return _pb_sync(t, cpu, lambda pb: _open_wd(t, pb))


def _fs_open(t, cpu):
    # FSOpen(Str255 name, short vRefNum, short *refNum): the data fork,
    # read-only as the runtime opens its project.
    from ..toolbox.files import FileError
    name = t.str255(_arg(cpu, 1)) if _arg(cpu, 1) else None
    try:
        fcb = t.process.files.open(_s16(_arg(cpu, 2)), 0, name, False, 3)
        err = 0
    except FileError as e:
        err, fcb = e.code, None
    if fcb is not None and _arg(cpu, 3):
        t.mem.w16(_arg(cpu, 3), fcb.refnum)
    if _trace_enabled():
        print(f"PPCFSOPEN name={name!r} vref={_s16(_arg(cpu, 2))} -> {err} "
              f"refnum={fcb.refnum if fcb else 0}", flush=True)
    return err


def _fs_read(t, cpu):
    # FSRead(short refNum, long *count, Ptr buffer): reads that many,
    # writes back how many it got; a short read is eofErr.
    from ..toolbox.files import FileError
    refnum, count_p, buf = _s16(_arg(cpu, 1)), _arg(cpu, 2), _arg(cpu, 3)
    count = _s32(t.mem.r32(count_p)) if count_p else 0
    try:
        data, err = t.process.files.read(refnum, max(count, 0))
    except FileError as e:
        data, err = b"", e.code
    if buf and data:
        t.mem.write(buf, data)
    if count_p:
        t.mem.w32(count_p, len(data))
    if _trace_enabled():
        print(f"PPCFSREAD refnum={refnum} count={count} -> {err} "
              f"data={data[:32].hex()} {data[:16]!r}", flush=True)
    return err


def _set_fpos(t, cpu):
    from ..toolbox.files import FileError
    try:
        _mark, err = t.process.files.set_fpos(_s16(_arg(cpu, 1)), _s16(_arg(cpu, 2)),
                                              _s32(_arg(cpu, 3)))
        return err
    except FileError as e:
        return e.code


def _fs_write(t, cpu):
    # FSWrite(refNum, long *count, buffer): writes that many, writes back
    # how many it wrote; a short write is eofErr.
    from ..toolbox.files import FileError, eofErr
    refnum, count_p, buf = _s16(_arg(cpu, 1)), _arg(cpu, 2), _arg(cpu, 3)
    count = _s32(t.mem.r32(count_p)) if count_p else 0
    data = t.mem.read(buf, max(count, 0)) if buf else b""
    try:
        written = t.process.files.write(refnum, data)
        err = 0 if written >= count else eofErr
    except FileError as e:
        written, err = 0, e.code
    if count_p:
        t.mem.w32(count_p, written)
    if _trace_enabled():
        print(f"PPCFSWRITE refnum={refnum} count={count} -> {err} "
              f"data={data[:16].hex()}", flush=True)
    return err


def _fs_close(t, cpu):
    from ..toolbox.files import FileError
    try:
        t.process.files.close(_s16(_arg(cpu, 1)))
        return 0
    except FileError as e:
        return e.code


def _open_driver(t, cpu):
    # OpenDriver(name: Ptr, refNum: Ptr) -> OSErr
    # Open a device driver; store a refNum at *refNum and return noErr.
    refnum_p = _arg(cpu, 2)
    if refnum_p:
        t.mem.w16(refnum_p, 1)        # driver refNum 1
    return 0


def _custom_get_file(t, cpu):
    # CustomGetFile(fileFilter, numTypes, typeList, dlgHook, where,
    #                dialogTitle, reply) -> OSErr
    # Standard File "get file" dialog.  Stub: pretend the user clicked OK
    # with an empty file spec, filling sfGood and a minimal FSSpec in the
    # reply record.
    reply_p = _arg(cpu, 7)
    if reply_p:
        t.mem.w8(reply_p, 1)            # sfGood = true
        t.mem.w8(reply_p + 1, 0)        # sfReject = false
        t.mem.w16(reply_p + 2, 0)       # sfItem = 0
        t.mem.w16(reply_p + 4, 0)       # sfFile.vRefNum = 0
        t.mem.w32(reply_p + 6, 0)       # sfFile.parID = 0
        t.mem.w8(reply_p + 10, 0)       # sfFile.name length = 0 (empty)
    return 0


def _control(t, cpu):
    # Control(paramBlock: CntrlParamPtr) -> OSErr
    # Device driver control call; no-op here, return noErr.
    return 0


def _pb_read_sync(t, cpu):
    # PBReadSync(refNum, countPtr, buffer) -> OSErr
    # Read from a driver; nothing to read, return eofErr.
    from ..toolbox.files import eofErr
    return eofErr


def _pb_write_sync(t, cpu):
    # PBWriteSync(refNum, countPtr, buffer) -> OSErr
    # Write to a driver; pretend it succeeded.
    count_p = _arg(cpu, 2)
    if count_p:
        t.mem.w32(count_p, _s32(t.mem.r32(count_p)))
    return 0


def _pb_control_sync(t, cpu):
    # PBControlSync(paramBlockPtr) -> OSErr
    return 0


def _pb_control_async(t, cpu):
    # PBControlAsync(paramBlockPtr) -> OSErr
    return 0


def _kill_io(t, cpu):
    # KillIO(refNum) -> OSErr
    return 0


def _find_folder(t, cpu):
    # FindFolder(vRefNum, folderType, createFolder, vRefOut, dirIDOut)
    # -> OSErr. The old stub wrote the folder-type OSType through the
    # dirID out-pointer; Settlers II Demo then built an FSSpec against
    # dirID 'pref' and faulted. Delegate to the 68k glue.
    from ..m68k.glue_files import FindFolder
    return FindFolder(t, _s16(_arg(cpu, 1)), _arg(cpu, 2) & 0xFFFFFFFF,
                      _arg(cpu, 3) & 0xFF, _arg(cpu, 4), _arg(cpu, 5)) & 0xFFFF


def _h_lock_hi(t, cpu):
    # HLockHi(Handle) -> OSErr
    return 0


def _inval_menu_bar(t, cpu):
    # InvalMenuBar() -> void
    return 0


def _get_menu_handle(t, cpu):
    # GetMenuHandle(menuID) -> MenuHandle
    h = t.process.heap.new_handle(8, clear=True)
    if h:
        return h
    return 0


def _get_res_attrs(t, cpu):
    # GetResAttrs(Handle) -> SignedByte
    return 0


def _res_error(t, cpu):
    # ResError() -> OSErr
    return 0


def _ae_manager_info(t, cpu):
    # AEManagerInfo(ComponentInstancePtr, AEManagerInfoPtr) -> OSErr
    return 0


def _ae_create_list(t, cpu):
    # AECreateList(factoring, factoredSize, isRecord, AEDescPtr) -> OSErr
    return 0


def _ae_duplicate_desc(t, cpu):
    # AEDuplicateDesc(AEDescPtr, AEDescPtr) -> OSErr
    return 0


def _ae_set_object_callbacks(t, cpu):
    # AESetObjectCallbacks(...) -> OSErr
    return 0


def _set_menu_item_text(t, cpu):
    # SetMenuItemText(MenuHandle, item, Str255) -> OSErr
    return 0


def _os_event_avail(t, cpu):
    # OSEventAvail(eventMask, EventRecordPtr) -> Boolean
    return 0


def _set_rect_rgn(t, cpu):
    # SetRectRgn(RgnHandle, short, short, short, short) -> OSErr
    return 0


def _unload_scrap(t, cpu):
    # UnloadScrap() -> OSErr
    return 0


def _new_rgn(t, cpu):
    # NewRgn() -> RgnHandle
    # Allocate a new empty region handle and return it.
    from ..toolbox.memmgr import noErr
    h = t.process.heap.new_handle(8, clear=True)
    if h:
        return h
    return 0


def _set_grow_zone(t, cpu):
    # SetGrowZone(growZoneProc) -> OSErr
    return 0


def _h_set_zone(t, cpu):
    # SetZone(zone) -> void - sets current heap zone
    return 0


def _new_color_dialog(t, cpu):
    # NewColorDialog(...) -> DialogPtr - creates color dialog
    h = t.process.heap.new_handle(8, clear=True)
    if h:
        return h
    return 0


def _pb_h_get_vol_sync(t, cpu):
    # PBHGetVolSync(volumeParamPtr) -> OSErr
    return 0


def _lm_get_sf_save_disk(t, cpu):
    # LMGetSFSaveDisk() -> Integer - vRefNum of last save disk
    return 0


def _pb_h_get_vol_parms_sync(t, cpu):
    # PBHGetVolParmsSync(volumeParamPtr) -> OSErr
    return 0


def _get_device_list(t, cpu):
    # GetDeviceList() -> UnitHandle - returns device list handle
    h = t.process.heap.new_handle(4, clear=True)
    if h:
        return h
    return 0


def _pb_h_open_df_sync(t, cpu):
    # PBHOpenDFSync(fileParamPtr) -> OSErr
    return 0


def _set_zone(t, cpu):
    # SetZone(zone) -> void - sets current heap zone
    return 0


def _test_device_attribute(t, cpu):
    # TestDeviceAttribute(device, attribute) -> Boolean
    return 0


def _get_next_device(t, cpu):
    # GetNextDevice(device) -> UnitHandle
    h = t.process.heap.new_handle(4, clear=True)
    if h:
        return h
    return 0


def _get_process_information(t, cpu):
    # GetProcessInformation(ProcessSerialNumberPtr, ProcessInfoRecPtr) -> OSErr
    return 0


def _get_front_process(t, cpu):
    # GetFrontProcess(ProcessSerialNumberPtr) -> OSErr
    return 0


def _same_process(t, cpu):
    # SameProcess(ProcessSerialNumberPtr, ProcessSerialNumberPtr, BooleanPtr) -> Boolean
    return 0


def _get_app_font(t, cpu):
    # GetAppFont() -> INTEGER
    return 0


def _get_def_font_size(t, cpu):
    # GetDefFontSize() -> INTEGER
    return 0


def _h_get_state(t, cpu):
    # HGetState(Handle) -> SignedByte
    return 0


def _h_set_state(t, cpu):
    # HSetState(Handle, SignedByte) -> OSErr
    return 0


def _get_ccursor(t, cpu):
    # GetCCursor(CursorPtr, CursHandle) -> OSErr
    return 0


def _ae_object_init(t, cpu):
    # AEObjectInit() -> OSErr
    return 0


def _ae_install_object_accessor(t, cpu):
    # AEInstallObjectAccessor(DescType, DescType, ProcPtr, LONGINT, Boolean) -> OSErr
    return 0


def _ae_create_desc(t, cpu):
    # AECreateDesc(DescType, Ptr, LONGINT, AEDescPtr) -> OSErr
    return 0


def _ae_create_apple_event(t, cpu):
    # AECreateAppleEvent(DescType, DescType, AEAddressDesc, LONGINT, LONGINT, AppleEventPtr) -> OSErr
    return 0


def _ae_dispose_desc(t, cpu):
    # AEDisposeDesc(AEDescPtr) -> OSErr
    return 0


def _ae_put_param_ptr(t, cpu):
    # AEPutParamPtr(AppleEvent, AEKeyword, DescType, Ptr, LONGINT) -> OSErr
    return 0


def _ae_send(t, cpu):
    # AESend(AppleEventPtr, AppleEventPtr, LONGINT, LONGINT, LONGINT, IdleProc, ProcPtr) -> OSErr
    return 0


def _fs_make_fsspec(t, cpu):
    # FSMakeFSSpec(vRefNum, dirID, fileName, FSSpec*): the PPC FSSpec is
    # long vRefNum, long parID, Str63 name — not the 68k glue's packed
    # short/long layout.
    from ..toolbox import files as fm
    from ..toolbox.files import FileError
    spec = _arg(cpu, 4)
    path = t.str255(_arg(cpu, 3)) if _arg(cpu, 3) else ""
    try:
        vol, d, leaf = t.process.files.resolve(_s16(_arg(cpu, 1)),
                                               _s32(_arg(cpu, 2)), path)
        if leaf is None:
            if d is vol.top:
                raise FileError(fm.dirNFErr)
            leaf, parid = d.name, d.parid
        else:
            if not fm.valid_name(leaf, 63):
                raise FileError(fm.bdNamErr)
            node = d.child(leaf)
            err = 0 if node is not None else fm.fnfErr
            if node is not None:
                leaf = node.name
            parid = d.cnid
    except FileError as e:
        return e.code
    if spec:
        t.mem.w32(spec, vol.vref & 0xFFFFFFFF)
        t.mem.w32(spec + 4, parid)
        t.set_str255(spec + 8, leaf[:63])
    return err


def _ppc_spec(t, spec):
    # A PPC FSSpec: long vRefNum, long parID, Str63 name. The 68k glue's
    # _spec parses the packed short/long layout, so PPC handlers unpack
    # the spec themselves and call the Files layer directly.
    return (_s32(t.mem.r32(spec)), _s32(t.mem.r32(spec + 4)),
            t.str255(spec + 8))


def _fsp_create(t, cpu):
    # FSpCreate(spec*, creator, fileType, scriptCode) -> OSErr
    from ..toolbox.files import FileError
    try:
        node = t.process.files.create(*_ppc_spec(t, _arg(cpu, 1)))
        node.type, node.creator = t.ostype(_arg(cpu, 3)), t.ostype(_arg(cpu, 2))
        t.process.files.metadata_changed(node)
    except FileError as e:
        return e.code
    return 0


def _fsp_open(t, cpu, rsrc):
    # FSpOpenDF/RF(spec*, permission, refNum*) -> OSErr
    from ..toolbox.files import FileError
    out = _arg(cpu, 3)
    if out:
        t.mem.w16(out, 0)
    try:
        fcb = t.process.files.open(*_ppc_spec(t, _arg(cpu, 1)), rsrc,
                                   _s16(_arg(cpu, 2)))
    except FileError as e:
        return e.code
    if out:
        t.mem.w16(out, fcb.refnum)
    return 0


def _fsp_open_df(t, cpu):
    return _fsp_open(t, cpu, False)


def _fsp_open_rf(t, cpu):
    return _fsp_open(t, cpu, True)


def _fsp_get_finfo(t, cpu):
    # FSpGetFInfo(spec*, FInfo*) -> OSErr
    from ..toolbox.files import FileError
    try:
        node = t.process.files.lookup_file(*_ppc_spec(t, _arg(cpu, 1)))
    except FileError as e:
        return e.code
    t.mem.write(_arg(cpu, 2), bytes(node.finfo))
    return 0


def _fsp_set_finfo(t, cpu):
    # FSpSetFInfo(spec*, FInfo*) -> OSErr
    from ..toolbox.files import FileError
    try:
        node = t.process.files.lookup_file(*_ppc_spec(t, _arg(cpu, 1)))
        if node.volume.lock_error:
            raise FileError(node.volume.lock_error)
        node.finfo[:] = t.mem.read(_arg(cpu, 2), 16)
        t.process.files.metadata_changed(node)
    except FileError as e:
        return e.code
    return 0


def _resolve_alias_file(t, cpu):
    # ResolveAliasFile(FSSpec*, resolveChain, *wasAliased, *aliasChanged):
    # macrt has no aliases; a spec naming a plain file resolves to itself.
    from ..toolbox.files import FileError
    spec = _arg(cpu, 1)
    try:
        vref = _s32(t.mem.r32(spec))
        parid = _s32(t.mem.r32(spec + 4))
        name = t.str255(spec + 8)
        t.process.files.lookup_file(vref, parid, name)
        err = 0
    except FileError as e:
        err = e.code
    except Exception:
        err = -43
    if _arg(cpu, 3):
        t.mem.w8(_arg(cpu, 3), 0)
    if _arg(cpu, 4):
        t.mem.w8(_arg(cpu, 4), 0)
    return err


def _get_eof(t, cpu):
    from ..toolbox.files import FileError
    try:
        size = t.process.files.get_eof(_s16(_arg(cpu, 1)))
        err = 0
    except FileError as e:
        size, err = 0, e.code
    if _arg(cpu, 2):
        t.mem.w32(_arg(cpu, 2), size)
    return err


def _get_vol(t, cpu):
    # GetVol(Str255 volName, short *vRefNum): name first, then the number.
    vol, given, _dirid = t.process.files.get_vol()
    name_p = _arg(cpu, 1)
    if name_p:
        name = vol.name.encode("mac_roman", "replace")[:255]
        t.mem.w8(name_p, len(name))
        t.mem.write(name_p + 1, name)
    out = _arg(cpu, 2)
    if out:
        t.mem.w16(out, given)
    return 0


def _get_vref_num(t, cpu):
    # GetVRefNum(vref) -> the volume's own reference number (a working
    # directory's number maps to its volume); 0 asks for the default.
    vref = _s16(_arg(cpu, 1))
    try:
        return t.process.files.volume_for(vref).vref if vref else \
            t.process.files.get_vol()[0].vref
    except Exception:
        return 0


# --- LMGet* low-memory accessors ------------------------------------------

def _lm_get_mbar_height(t, cpu):
    from ..toolbox import lowmem
    return t.mem.r16(lowmem.MBarHeight)


def _lm_get_sys_map(t, cpu):
    from ..toolbox import lowmem
    return t.mem.r32(lowmem.SysMapHndl)


def _lm_get_top_map(t, cpu):
    from ..toolbox import lowmem
    return t.process.world.r32(lowmem.TopMapHndl)


def _lm_get_cur_map(t, cpu):
    from ..toolbox import lowmem
    return t.process.world.r16(lowmem.CurMap)


# --- QuickDraw utilities / misc -------------------------------------------

def _set_rect(t, cpu):
    from ..m68k.glue_quickdraw import SetRect
    SetRect(t, _arg(cpu, 1), _s16(_arg(cpu, 2)), _s16(_arg(cpu, 3)),
            _s16(_arg(cpu, 4)), _s16(_arg(cpu, 5)))
    return 0


def _inset_rect(t, cpu):
    from ..m68k.glue_quickdraw import InsetRect
    InsetRect(t, _arg(cpu, 1), _s16(_arg(cpu, 2)), _s16(_arg(cpu, 3)))
    return 0


def _block_move(t, cpu):
    n = _s32(_arg(cpu, 3))
    if n > 0:
        t.mem.move(_arg(cpu, 1), _arg(cpu, 2), n)
    return 0


def _bit_tst(t, cpu):
    p, n = _arg(cpu, 1), _arg(cpu, 2)
    byte = t.mem.r8(p + (n >> 3))
    return 1 if byte & (0x80 >> (n & 7)) else 0


def _bit_set(t, cpu):
    p, n = _arg(cpu, 1), _arg(cpu, 2)
    at = p + (n >> 3)
    t.mem.w8(at, t.mem.r8(at) | (0x80 >> (n & 7)))
    return 0


def _new_handle_clear(t, cpu):
    return _heap(t).new_handle(_arg(cpu, 1) & 0xFFFFFFFF, clear=True)


def _new_ptr_clear(t, cpu):
    return _heap(t).new_ptr(_arg(cpu, 1) & 0xFFFFFFFF, clear=True)


def _free_mem(t, cpu):
    return _heap(t).free_bytes(grow=False)


def _max_block(t, cpu, sys_zone=False):
    return _heap(t).max_block()


def _compact_mem(t, cpu):
    heap = _heap(t)
    size = _arg(cpu, 1) & 0xFFFFFFFF
    if heap.max_block(grow=False) < size:
        heap.compact()
    return heap.max_block()


def _purge_mem(t, cpu):
    ok = _heap(t).purge_for(_arg(cpu, 1) & 0xFFFFFFFF)
    t.set_mem_err(0 if ok else -108)
    return 0


def _purge_space(t, cpu):
    return _heap(t).purge_space()[0]


def _snd_sound_manager_version(t, cpu):
    from ..m68k.glue_sound import SndSoundManagerVersion
    return SndSoundManagerVersion(t)


def _reserve_mem(t, cpu):
    ok = _heap(t).reserve(_arg(cpu, 1) & 0xFFFFFFFF)
    t.set_mem_err(0 if ok else -108)
    return 0


def _new_c_window(t, cpu):
    # NewCWindow(storage, bounds, title, visible, procID, behind, goAway,
    # refCon): the CFM argument order, as the 68k glue takes it.
    from ..m68k.glue_cport import NewCWindow
    rec = NewCWindow(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3),
                     bool(_arg(cpu, 4) & 0xFF), _s16(_arg(cpu, 5)),
                     _arg(cpu, 6), bool(_arg(cpu, 7) & 0xFF), _arg(cpu, 8))
    return _ptr(t, rec)


def _append_res_menu(t, cpu):
    from ..m68k.glue_menus import AppendResMenu
    AppendResMenu(t, _arg(cpu, 1), _arg(cpu, 2) & 0xFFFFFFFF)
    return 0


def _te_new(t, cpu):
    from ..m68k.glue_textedit import TENew
    return TENew(t, _arg(cpu, 1), _arg(cpu, 2))


def _lm_get_te_scrp_handle(t, cpu):
    # LMGetTEScrpHandle() -> Handle: TextEdit's scrap handle. A PPC-only
    # boot never creates it (TEInit's 68k state does), so programs that
    # resize it first (MPEGSplit) dereferenced nil. Make an empty one.
    from ..toolbox import lowmem
    h = t.mem.r32(lowmem.TEScrpHandle)
    if not h:
        h = _heap(t).new_handle(0)
        if h:
            t.mem.w32(lowmem.TEScrpHandle, h)
    return h


def _lm_set_te_scrp_length(t, cpu):
    from ..toolbox.textedit import set_scrap_length
    set_scrap_length(t.process.world, _arg(cpu, 1))
    return 0


def _te_paste(t, cpu):
    from ..m68k.glue_textedit import TEPaste
    TEPaste(t, _arg(cpu, 1))
    return 0


def _te_update(t, cpu):
    # TEUpdate(te, rgn): redraw within the region's bounding box.
    from ..m68k.glue_textedit import TEUpdate
    rgn = _arg(cpu, 2)
    if not rgn:
        return 0
    contents = t.mem.r32(rgn)
    if not contents:
        return 0
    TEUpdate(t, contents + 2, _arg(cpu, 1))   # region: size word, then bbox
    return 0


def _text_font(t, cpu):
    from ..m68k.glue_quickdraw import TextFont
    TextFont(t, _s16(_arg(cpu, 1)))
    return 0


def _text_face(t, cpu):
    from ..m68k.glue_quickdraw import TextFace
    TextFace(t, _arg(cpu, 1) & 0xFF)
    return 0


def _text_size(t, cpu):
    from ..m68k.glue_quickdraw import TextSize
    TextSize(t, _s16(_arg(cpu, 1)))
    return 0


def _get_font_info(t, cpu):
    from ..m68k.glue_quickdraw import GetFontInfo
    GetFontInfo(t, _arg(cpu, 1))
    return 0


def _empty_rgn(t, cpu):
    from ..m68k.glue_quickdraw import EmptyRgn
    return 1 if EmptyRgn(t, _arg(cpu, 1)) else 0


def _inval_rect(t, cpu):
    from ..m68k.glue_windows import InvalRect
    InvalRect(t, _arg(cpu, 1))
    return 0


def _new_palette(t, cpu):
    size = _arg(cpu, 1) & 0xFFFF
    return _heap(t).new_handle(max(64, size * 8 + 16), clear=True)


def _init_graf(t, cpu):
    # InitGraf(thePort): lay out the QD globals there, screenBits and all.
    # The 68k glue also moves the partition's A5 world to the caller's,
    # which a PowerPC guest has no A5 to move.
    from ..toolbox.quickdraw import init_qd_globals
    init_qd_globals(t.mem, _arg(cpu, 1), t.system.screen_of(t.process))
    return 0


def _lm_get_cur_ap_name(t, cpu):
    from ..toolbox import lowmem
    return lowmem.CurApName


def _recover_handle(t, cpu):
    return _heap(t).recover_handle(_arg(cpu, 1))


def _get_gworld_pixmap(t, cpu):
    from ..m68k.glue_gworld import GetGWorldPixMap
    return GetGWorldPixMap(t, _arg(cpu, 1))


def _block_move_data(t, cpu):
    n = _arg(cpu, 3) & 0xFFFFFFFF
    if n:
        t.mem.move(_arg(cpu, 1), _arg(cpu, 2), n)
    return 0


def _c2pstr(t, cpu):
    # c2pstr(char *): rewrite the C string at the pointer as a Pascal
    # string there (length byte, then the characters), return it.
    p = _arg(cpu, 1)
    if not p:
        return 0
    chars = bytearray()
    while len(chars) < 255:
        b = t.mem.r8(p + len(chars))
        if not b:
            break
        chars.append(b)
    t.mem.w8(p, len(chars))
    t.mem.write(p + 1, bytes(chars))
    return p


def _clip_rect(t, cpu):
    from ..m68k.glue_quickdraw import ClipRect
    ClipRect(t, _arg(cpu, 1))
    return 0


def _copy_rgn(t, cpu):
    from ..m68k.glue_quickdraw import CopyRgn
    CopyRgn(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _draw_controls(t, cpu):
    from ..m68k.glue_controls import DrawControls
    DrawControls(t, _arg(cpu, 1))
    return 0


def _erase_rect(t, cpu):
    t.tb.EraseRect(_rect(t, cpu, 1))
    return 0


def _get_control_value(t, cpu):
    from ..m68k.glue_controls import GetControlValue
    return GetControlValue(t, _arg(cpu, 1)) & 0xFFFF


def _get_ct_seed(t, cpu):
    from ..m68k.glue_color import GetCTSeed
    return GetCTSeed(t)


def _get_gworld(t, cpu):
    from ..m68k.glue_gworld import GetGWorld
    GetGWorld(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _get_pix_base_addr(t, cpu):
    from ..m68k.glue_gworld import GetPixBaseAddr
    return GetPixBaseAddr(t, _arg(cpu, 1))


def _hide_control(t, cpu):
    from ..m68k.glue_controls import HideControl
    HideControl(t, _arg(cpu, 1))
    return 0


def _hilite_control(t, cpu):
    from ..m68k.glue_controls import HiliteControl
    HiliteControl(t, _arg(cpu, 1), _s16(_arg(cpu, 2)))
    return 0


def _hide_dialog_item(t, cpu):
    from ..m68k.glue_dialogs import HideDialogItem
    HideDialogItem(t, _arg(cpu, 1), _s16(_arg(cpu, 2)))
    return 0


def _lm_get_mem_err(t, cpu):
    from ..toolbox import lowmem
    return t.mem.r16s(lowmem.MemErr)


def _lm_get_window_list(t, cpu):
    from ..toolbox import lowmem
    return t.mem.r32(lowmem.WindowList)


def _lock_pixels(t, cpu):
    from ..m68k.glue_gworld import LockPixels
    return 1 if LockPixels(t, _arg(cpu, 1)) else 0


def _new_control(t, cpu):
    from ..m68k.glue_controls import NewControl
    return NewControl(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3),
                      bool(_arg(cpu, 4) & 0xFF), _s16(_arg(cpu, 5)),
                      _s16(_arg(cpu, 6)), _s16(_arg(cpu, 7)),
                      _s16(_arg(cpu, 8)), _arg(cpu, 9))


def _offset_rect(t, cpu):
    from ..m68k.glue_quickdraw import OffsetRect
    OffsetRect(t, _arg(cpu, 1), _s16(_arg(cpu, 2)), _s16(_arg(cpu, 3)))
    return 0


def _sect_rect(t, cpu):
    from ..m68k.glue_quickdraw import SectRect
    return 1 if SectRect(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3)) else 0


def _set_control_title(t, cpu):
    from ..m68k.glue_controls import SetControlTitle
    SetControlTitle(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _set_gworld(t, cpu):
    from ..m68k.glue_gworld import SetGWorld
    SetGWorld(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _set_origin(t, cpu):
    from ..m68k.glue_quickdraw import SetOrigin
    SetOrigin(t, _s16(_arg(cpu, 1)), _s16(_arg(cpu, 2)))
    return 0


def _valid_rect(t, cpu):
    t.tb.ValidRect(_rect(t, cpu, 1))
    return 0


def _unlock_pixels(t, cpu):
    from ..m68k.glue_gworld import UnlockPixels
    UnlockPixels(t, _arg(cpu, 1))
    return 0


def _stack_space(t, cpu):
    # Bytes available below the stack pointer: down to ApplLimit,
    # which the guest's SetApplLimit may have lowered to leave the
    # stack more room.
    from ..toolbox import lowmem
    bottom = t.process.world.r32(lowmem.ApplLimit)
    if not bottom:
        bottom = getattr(t.process, "ppc_stack_bottom", 0) or 0
    return max(0, cpu.r(1) - bottom) & 0xFFFFFFFF


def _std_bits(t, cpu):
    # StdBits(BitMap*, rowBytes, bounds) -> Ptr: the bitmap's baseAddr.
    p = _arg(cpu, 1)
    return t.mem.r32(p) if p else 0


def _local_to_global(t, cpu):
    from ..m68k.glue_quickdraw import LocalToGlobal
    LocalToGlobal(t, _arg(cpu, 1))
    return 0


def _open_cport(t, cpu):
    from ..m68k.glue_cport import OpenCPort
    OpenCPort(t, _arg(cpu, 1))
    return 0


def _fore_color(t, cpu):
    from ..m68k.glue_color import ForeColor
    ForeColor(t, _s16(_arg(cpu, 1)))
    return 0


def _back_color(t, cpu):
    from ..m68k.glue_color import BackColor
    BackColor(t, _s16(_arg(cpu, 1)))
    return 0


def _draw_picture(t, cpu):
    from ..m68k.glue_pict import DrawPicture
    DrawPicture(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _get_gdevice(t, cpu):
    from ..m68k.glue_color import GetGDevice
    return GetGDevice(t)


def _set_gdevice(t, cpu):
    from ..m68k.glue_color import SetGDevice
    SetGDevice(t, _arg(cpu, 1))
    return 0


def _new_pixmap(t, cpu):
    # NewPixMap() -> PixMapHandle. Shark! Shark!'s offscreen PixMap
    # came from here unimplemented (nil record, pattern-filled
    # pmTable), and faulted copying the main screen's colour-table
    # seed into it.
    from ..m68k.glue_cport import NewPixMap
    return NewPixMap(t)


def _dispose_pixmap(t, cpu):
    from ..m68k.glue_cport import DisposePixMap
    DisposePixMap(t, _arg(cpu, 1))
    return 0


def _copy_pixmap(t, cpu):
    from ..m68k.glue_cport import CopyPixMap
    CopyPixMap(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _get_ctable(t, cpu):
    from ..m68k.glue_color import GetCTable
    return GetCTable(t, _s16(_arg(cpu, 1)))


def _copy_bits(t, cpu):
    # CopyBits(srcBits, dstBits, srcRect, dstRect, mode, maskRgn):
    # Shark! Shark! blits its framebuffer this way every frame.
    from ..m68k.glue_quickdraw import CopyBits
    CopyBits(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3), _arg(cpu, 4),
             _s16(_arg(cpu, 5)), _arg(cpu, 6))
    return 0


def _microseconds(t, cpu):
    # Microseconds(microseconds *) -> void: 64-bit count at the pointer.
    from ..m68k.glue_os import microseconds
    p = _arg(cpu, 1)
    if p:
        us = microseconds()
        t.mem.w32(p, (us >> 32) & 0xFFFFFFFF)
        t.mem.w32(p + 4, us & 0xFFFFFFFF)
    return 0


def _random(t, cpu):
    from ..m68k.glue_quickdraw import Random
    return Random(t) & 0xFFFF


def _new_gworld(t, cpu):
    from ..m68k.glue_gworld import NewGWorld
    if _trace_enabled():
        bp = _arg(cpu, 3)
        print(f"PPCGW gw={_arg(cpu, 1):#x} depth={_s32(_arg(cpu, 2))} "
              f"boundsptr={bp:#x} rect={t.mem.r_rect(bp) if bp else None} raw={t.mem.read(bp, 8).hex() if bp else ''} "
              f"ct={_arg(cpu, 4):#x} gdh={_arg(cpu, 5):#x} flags={_s32(_arg(cpu, 6))} lr={cpu.lr:#x} r1={cpu.r(1):#x} "
              f"devices={t.system.devices is not None}", flush=True)
    return NewGWorld(t, _arg(cpu, 1), _s32(_arg(cpu, 2)), _arg(cpu, 3),
                     _arg(cpu, 4), _arg(cpu, 5), _s32(_arg(cpu, 6)))


def _dispose_gworld(t, cpu):
    from ..m68k.glue_gworld import DisposeGWorld
    DisposeGWorld(t, _arg(cpu, 1))
    return 0


def _get_new_dialog(t, cpu):
    from ..m68k.glue_dialogs import GetNewDialog
    rec = GetNewDialog(t, _s16(_arg(cpu, 1)), _arg(cpu, 2), _s32(_arg(cpu, 3)))
    return rec.addr if hasattr(rec, "addr") else (rec or 0)


def _dispose_dialog(t, cpu):
    from ..m68k.glue_dialogs import DisposeDialog
    DisposeDialog(t, _arg(cpu, 1))
    return 0


def _close_dialog(t, cpu):
    from ..m68k.glue_dialogs import CloseDialog
    CloseDialog(t, _arg(cpu, 1))
    return 0


def _modal_dialog(t, cpu):
    # The guest's filter UPP is a PowerPC descriptor macrt can't call
    # from the 68k dialog glue; run the modal loop without a filter.
    from ..m68k.glue_dialogs import ModalDialog
    ModalDialog(t, 0, _arg(cpu, 2))
    return 0


def _get_dialog_item(t, cpu):
    from ..m68k.glue_dialogs import GetDialogItem
    GetDialogItem(t, _arg(cpu, 1), _s16(_arg(cpu, 2)), _arg(cpu, 3),
                  _arg(cpu, 4), _arg(cpu, 5))
    return 0


def _set_dialog_item(t, cpu):
    from ..m68k.glue_dialogs import SetDialogItem
    SetDialogItem(t, _arg(cpu, 1), _s16(_arg(cpu, 2)), _arg(cpu, 3),
                  _arg(cpu, 4), _arg(cpu, 5))
    return 0


def _get_dialog_item_text(t, cpu):
    from ..m68k.glue_dialogs import GetDialogItemText
    GetDialogItemText(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _set_dialog_item_text(t, cpu):
    from ..m68k.glue_dialogs import SetDialogItemText
    SetDialogItemText(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _get_icon(t, cpu):
    return t.tb.GetResource("ICON", _s16(_arg(cpu, 1)))


def _frame_round_rect(t, cpu):
    t.tb.FrameRoundRect(_rect(t, cpu, 1), _s16(_arg(cpu, 2)), _s16(_arg(cpu, 3)))
    return 0


def _pen_size(t, cpu):
    from ..m68k.glue_quickdraw import PenSize
    PenSize(t, _s16(_arg(cpu, 1)), _s16(_arg(cpu, 2)))
    return 0


def _pen_normal(t, cpu):
    from ..m68k.glue_quickdraw import PenNormal
    PenNormal(t)
    return 0


def _get_scrap(t, cpu):
    # An empty clipboard: size 0, which is what an idle guest asks about.
    return 0


# STRuntime (FinderMind's framework): minimal native stand-ins.  The
# runtime object model (windows, controls, lists) is its own; what
# these do here is keep the guest's startup sequence moving while the
# trace shows which calls it actually depends on.
def _runtime_alloc(t, cpu):
    try:
        return _heap(t).new_ptr(256, clear=True)
    except Exception:
        return 0


HANDLERS = {
    # QuickDraw / Window / Menu / Dialog / TextEdit initialization
    "InitGraf": _init_graf, "InitFonts": _no_op, "InitWindows": _no_op,
    "InitMenus": _no_op, "InitDialogs": _no_op, "InitTE": _no_op,
    "InitCursor": _no_op, "CQDInit": _no_op, "QDInit": _no_op,
    # Events, mouse, timing
    "TickCount": _tick_count, "GetNextEvent": _get_next_event,
    "WaitNextEvent": _wait_next_event, "EventAvail": _event_avail,
    "FlushEvents": lambda t, c: (t.tb.FlushEvents(_arg(c, 1) & 0xFFFF,
                                                  _arg(c, 2) & 0xFFFF), 0)[1],
    "GetMouse": _get_mouse,
    "Button": lambda t, c: 1 if t.tb.Button() else 0,
    "StillDown": lambda t, c: 1 if t.tb.StillDown() else 0,
    "WaitMouseUp": lambda t, c: 1 if t.tb.WaitMouseUp() else 0,
    "Delay": _delay,
    # Windows
    "NewWindow": _new_window, "GetNewWindow": _get_new_window,
    "CloseWindow": lambda t, c: _window_call(t, c, "CloseWindow"),
    "DisposeWindow": lambda t, c: _window_call(t, c, "DisposeWindow"),
    "ShowWindow": lambda t, c: _window_call(t, c, "ShowWindow"),
    "HideWindow": lambda t, c: _window_call(t, c, "HideWindow"),
    "SelectWindow": lambda t, c: _window_call(t, c, "SelectWindow"),
    "BringToFront": lambda t, c: _window_call(t, c, "BringToFront"),
    "FrontWindow": _front_window, "FindWindow": _find_window,
    "BeginUpdate": lambda t, c: _window_call(t, c, "BeginUpdate"),
    "EndUpdate": lambda t, c: _window_call(t, c, "EndUpdate"),
    "SetWTitle": _set_w_title, "GetWTitle": _get_w_title,
    "SetWRefCon": _set_w_refcon, "GetWRefCon": _get_w_refcon,
    "MoveWindow": _move_window, "SizeWindow": _size_window,
    "ZoomWindow": _zoom_window,
    # Menus
    "NewMenu": _new_menu, "GetMenu": _get_menu, "InsertMenu": _insert_menu,
    "GetMHandle": _get_m_handle,
    "MenuSelect": _menu_select, "MenuKey": _menu_key,
    "SetItem": lambda t, c: _menu_item_string(t, c, True),
    "GetItem": lambda t, c: _menu_item_string(t, c, False),
    "CountMItems": _count_m_items,
    "DrawMenuBar": lambda t, c: (t.tb.DrawMenuBar(), 0)[1],
    "ClearMenuBar": lambda t, c: (t.tb.ClearMenuBar(), 0)[1],
    "HiliteMenu": lambda t, c: (t.tb.HiliteMenu(_s16(_arg(c, 1))), 0)[1],
    "DeleteMenu": lambda t, c: (t.tb.DeleteMenu(_s16(_arg(c, 1))), 0)[1],
    "EnableItem": lambda t, c: (t.tb.EnableItem(_menu_by_id(t, c), _s16(_arg(c, 2))), 0)[1],
    "DisableItem": lambda t, c: (t.tb.DisableItem(_menu_by_id(t, c), _s16(_arg(c, 2))), 0)[1],
    "CheckItem": lambda t, c: (t.tb.CheckItem(_menu_by_id(t, c), _s16(_arg(c, 2)), bool(_arg(c, 3) & 0xFF)), 0)[1],
    "SetItemMark": lambda t, c: (t.tb.SetItemMark(_menu_by_id(t, c), _s16(_arg(c, 2)), chr(_arg(c, 3) & 0xFF)), 0)[1],
    # Memory manager
    "NewHandle": _new_handle, "NewPtr": _new_ptr,
    "DisposeHandle": _dispose_handle, "DisposePtr": _dispose_ptr,
    "GetHandleSize": _get_handle_size, "GetPtrSize": _get_ptr_size,
    "SetHandleSize": _set_handle_size, "SetPtrSize": _set_ptr_size,
    "HandTo": _hand_to, "HandToHand": _hand_to_hand, "MemError": _mem_error,
    "PtrAndHand": _ptr_and_hand, "PtrToHand": _ptr_to_hand,
    "GetDCtlEntry": _get_dctl_entry, "DrvrInstall": _drvr_install,
    "NewEmptyHandle": lambda t, c: _heap(t).new_empty_handle(),
    "HLock": _no_op, "HUnlock": _no_op, "HPurge": _no_op, "HNoPurge": _no_op,
    "MoveHHi": _no_op, "EmptyHandle": _no_op,
    # Resources
    "GetResource": _get_resource, "Get1Resource": _get_resource,
    "GetNamedResource": _get_named_resource,
    "Get1NamedResource": _get_named_resource,
    "ReleaseResource": _release_resource, "LoadResource": _load_resource,
    "SizeResource": _size_resource, "GetString": _get_string,
    "GetIndString": _get_ind_string, "CountResources": _count_resources,
    "Count1Resources": _count_resources, "GetIndResource": _get_ind_resource,
    "Get1IndResource": _get_ind_resource, "GetResInfo": _get_res_info,
    "DetachResource": _no_op, "SetResLoad": _no_op, "UpdateResFile": _no_op,
    # Misc OS / toolbox
    "ExitToShell": _exit_to_shell, "SysBeep": _sys_beep, "Gestalt": _gestalt,
    "GetResourceInfo": _no_op,
    "TEInit": _no_op, "__setjmp": _no_op,
    "GetApplLimit": _get_appl_limit, "SetApplLimit": _set_appl_limit,
    "LMGetApplLimit": _get_appl_limit, "LMSetApplLimit": _set_appl_limit,
    "LMGetCurStackBase": _lm_get_cur_stack_base,
    "MaxApplZone": _max_appl_zone, "MoreMasters": _no_op,
    "GetZone": _get_zone, "InfoScrap": _info_scrap, "LoadScrap": _no_op,
    "GetCursor": _get_cursor, "SetCursor": _no_op,
    "SysEnvirons": _sys_environs,
    "GetScriptManagerVariable": _no_op, "SetScriptManagerVariable": _no_op,
    "DebugStr": _debug_str, "GetMainDevice": _get_main_device,
    "GetDateTime": _get_date_time,
    "GetTrapAddress": _get_trap_address, "NGetTrapAddress": _get_trap_address,
    "DrawString": _draw_string, "SetPt": _set_pt, "GetKeys": _get_keys,
    "GetPort": _get_port, "SetPort": _set_port,
    "PBOpenWDSync": _pb_open_wd,
    "FSOpen": _fs_open, "FSRead": _fs_read, "FSClose": _fs_close,
    "FSMakeFSSpec": _fs_make_fsspec, "ResolveAliasFile": _resolve_alias_file,
    "FSpCreate": _fsp_create, "FSpOpenDF": _fsp_open_df,
    "FSpOpenRF": _fsp_open_rf, "FSpGetFInfo": _fsp_get_finfo,
    "FSpSetFInfo": _fsp_set_finfo,
    "GetEOF": _get_eof, "SetFPos": _set_fpos, "FSWrite": _fs_write,
    "PBGetCatInfoSync": _pb_get_cat_info, "PBGetCatInfoAsync": _pb_get_cat_info,
    "PBSetCatInfoSync": _pb_set_cat_info, "PBSetCatInfoAsync": _pb_set_cat_info,
    "PBGetFInfoSync": lambda t, c: _pb_get_finfo(t, c, False),
    "PBHGetFInfoSync": lambda t, c: _pb_get_finfo(t, c, True),
    "PBGetVInfoSync": lambda t, c: _pb_get_vinfo(t, c, False),
    "PBHGetVInfoSync": lambda t, c: _pb_get_vinfo(t, c, True),
    "GetVol": _get_vol, "GetVRefNum": _get_vref_num,
    "LMGetMBarHeight": _lm_get_mbar_height, "LMGetSysMap": _lm_get_sys_map,
    "LMGetTopMap": _lm_get_top_map, "LMGetCurMap": _lm_get_cur_map,
    "SetRect": _set_rect, "InsetRect": _inset_rect, "BlockMove": _block_move,
    "BitTst": _bit_tst, "BitSet": _bit_set,
    "NewHandleClear": _new_handle_clear, "NewPtrClear": _new_ptr_clear,
    "FreeMem": _free_mem, "MaxBlock": _max_block, "CompactMem": _compact_mem,
    "PurgeMem": _purge_mem, "PurgeSpace": _purge_space, "ReserveMem": _reserve_mem,
    "SndSoundManagerVersion": _snd_sound_manager_version,
    "HMGetBalloons": _no_op, "AEInstallCoercionHandler": _no_op,
    "NewCWindow": _new_c_window,
    "AppendResMenu": _append_res_menu, "TENew": _te_new,
    "LMGetTEScrpHandle": _lm_get_te_scrp_handle,
    "LMSetTEScrpLength": _lm_set_te_scrp_length,
    "TEPaste": _te_paste, "TEUpdate": _te_update,
    "TextFont": _text_font, "TextFace": _text_face, "TextSize": _text_size,
    "GetFontInfo": _get_font_info, "EmptyRgn": _empty_rgn,
    "InvalRect": _inval_rect,
    "NewPalette": _new_palette, "SetPalette": _no_op, "GetScrap": _get_scrap,
    "LMGetCurApName": _lm_get_cur_ap_name, "RecoverHandle": _recover_handle,
    "GetGWorldPixMap": _get_gworld_pixmap,
    "BlockMoveData": _block_move_data, "c2pstr": _c2pstr,
    "ClipRect": _clip_rect, "CopyRgn": _copy_rgn, "DrawControls": _draw_controls,
    "EraseRect": _erase_rect, "GetControlValue": _get_control_value,
    "GetCTSeed": _get_ct_seed, "GetGWorld": _get_gworld,
    "GetPixBaseAddr": _get_pix_base_addr, "HideControl": _hide_control,
    "HiliteControl": _hilite_control, "HideDialogItem": _hide_dialog_item,
    "LMGetMemErr": _lm_get_mem_err, "LMGetWindowList": _lm_get_window_list,
    "LockPixels": _lock_pixels, "NewControl": _new_control,
    "OffsetRect": _offset_rect, "SectRect": _sect_rect,
    "SetControlTitle": _set_control_title, "LocalToGlobal": _local_to_global,
    "OpenCPort": _open_cport, "ForeColor": _fore_color,
    "BackColor": _back_color, "DrawPicture": _draw_picture,
    "SetGWorld": _set_gworld, "SetOrigin": _set_origin,
    "ValidRect": _valid_rect, "UnlockPixels": _unlock_pixels,
    "StackSpace": _stack_space, "StdBits": _std_bits, "ShowHide": _no_op,
    "GetGDevice": _get_gdevice, "SetGDevice": _set_gdevice,
    "NewPixMap": _new_pixmap, "DisposePixMap": _dispose_pixmap,
    "CopyPixMap": _copy_pixmap, "GetCTable": _get_ctable,
    "CopyBits": _copy_bits, "Microseconds": _microseconds,
    "Random": _random,
    "NewGWorld": _new_gworld, "DisposeGWorld": _dispose_gworld,
    "OpenDriver": _open_driver,
    "CustomGetFile": _custom_get_file,
    "Control": _control,
    "PBReadSync": _pb_read_sync,
    "PBWriteSync": _pb_write_sync,
    "PBControlSync": _pb_control_sync,
    "PBControlAsync": _pb_control_async,
    "KillIO": _kill_io,
    "UnloadScrap": _unload_scrap,
    "HSetZone": _h_set_zone,
    "NewColorDialog": _new_color_dialog,
    "PBHGetVolSync": _pb_h_get_vol_sync,
    "LMGetSFSaveDisk": _lm_get_sf_save_disk,
    "PBHGetVolParmsSync": _pb_h_get_vol_parms_sync,
    "GetDeviceList": _get_device_list,
    "PBHOpenDFSync": _pb_h_open_df_sync,
    "SetZone": _set_zone,
    "TestDeviceAttribute": _test_device_attribute,
    "GetNextDevice": _get_next_device,
    "FindFolder": _find_folder,
    "HLockHi": _h_lock_hi,
    "InvalMenuBar": _inval_menu_bar,
    "GetMenuHandle": _get_menu_handle,
    "GetResAttrs": _get_res_attrs,
    "ResError": _res_error,
    "AEManagerInfo": _ae_manager_info,
    "AECreateList": _ae_create_list,
    "AEDuplicateDesc": _ae_duplicate_desc,
    "AESetObjectCallbacks": _ae_set_object_callbacks,
    "SetMenuItemText": _set_menu_item_text,
    "OSEventAvail": _os_event_avail,
    "SetRectRgn": _set_rect_rgn,
    "NewRgn": _new_rgn,
    "GetProcessInformation": _get_process_information,
    "GetFrontProcess": _get_front_process,
    "SameProcess": _same_process,
    "GetAppFont": _get_app_font,
    "GetDefFontSize": _get_def_font_size,
    "HGetState": _h_get_state,
    "HSetState": _h_set_state,
    "GetCCursor": _get_ccursor,
    "AEObjectInit": _ae_object_init,
    "AEInstallObjectAccessor": _ae_install_object_accessor,
    "AECreateDesc": _ae_create_desc,
    "AECreateAppleEvent": _ae_create_apple_event,
    "AEDisposeDesc": _ae_dispose_desc,
    "AEPutParamPtr": _ae_put_param_ptr,
    "AESend": _ae_send,
    "GetNewDialog": _get_new_dialog, "DisposeDialog": _dispose_dialog,
    "CloseDialog": _close_dialog, "ModalDialog": _modal_dialog,
    "GetDialogItem": _get_dialog_item, "SetDialogItem": _set_dialog_item,
    "GetDialogItemText": _get_dialog_item_text,
    "SetDialogItemText": _set_dialog_item_text, "GetIcon": _get_icon,
    "FrameRoundRect": _frame_round_rect, "PenSize": _pen_size,
    "PenNormal": _pen_normal, "AEInteractWithUser": _no_op,
    "TECustomHook": _no_op, "CallUniversalProc": _no_op,
    "PrOpen": _no_op, "PrClose": _no_op, "PrintDefault": _no_op,
    "CurResFile": _cur_res_file, "ParamText": _param_text,
    "LMGetCurDirStore": _lm_get_cur_dir_store,
    "LMSetCurDirStore": _lm_set_cur_dir_store,
    "OpenResFile": _open_res_file, "ShowCursor": _no_op,
    "SetEntries": _set_entries, "MakeITable": _make_itable,
    "GetSharedLibrary": _get_shared_library, "FindSymbol": _find_symbol,
    "StopAlert": _stop_alert, "CautionAlert": _caution_alert,
    "Alert": _alert, "NoteAlert": _note_alert, "GetOSEvent": _get_os_event,
    "NewRoutineDescriptor": _new_routine_descriptor,
    "DisposeRoutineDescriptor": _no_op,
    "AEInstallEventHandler": _no_op,
    "NavServicesCanRun": _no_op, "OpenDefaultComponent": _no_op,
    # STRuntime framework (minimal stand-ins; see note above)
    "RuntimeInit": _no_op, "RuntimeRun": _no_op,
    "RuntimeNewObject": _runtime_alloc, "RuntimeLockObject": _no_op,
    "RuntimeUnlockObject": _no_op, "RuntimeNilObject": _no_op,
    "RuntimeCreateWindow": _runtime_alloc, "RuntimeCloseWindow": _no_op,
    "RuntimeMsgBox": _no_op, "RuntimeMenuReference": _no_op,
    "RuntimeControlReference": _no_op, "RuntimeControlFetch": _no_op,
    "RuntimeAddString": _runtime_alloc, "RuntimeListAddRow": _no_op,
    "RuntimeBackgroundTask": _no_op, "RuntimeStackCheck": _no_op,
}


def _trace_enabled() -> bool:
    return bool(os.environ.get("MACRT_PPC_TRACE"))


def dispatch_import(t, cpu, info: ImportInfo) -> int | None:
    """Call the import at a synthesized stub.  ``t`` is the Runner.
    Returns the value for r3, or None to stop the run cleanly."""
    if info.is_exit:
        return None
    if _trace_enabled():
        regs = " ".join(f"r{n}={cpu.r(n):#x}" for n in range(3, 11))
        print(f"PPCIMPORT {info.library}:{info.name} {regs}", flush=True)
    handler = HANDLERS.get(info.name)
    if handler is None:
        seen = getattr(t.process, "ppc_import_seen", None)
        if seen is None:
            seen = t.process.ppc_import_seen = set()
        key = (info.library, info.name)
        if key not in seen:
            seen.add(key)
            log.warning("unimplemented PPC import: %s:%s (returning 0)",
                        info.library, info.name)
        return 0
    try:
        result = handler(t, cpu)
    except Exception as exc:
        # A killed process must stay killed: swallowing ProcessKilled
        # would turn a survey shutdown inside ModalDialog into a fake
        # DisposeDialog/ExitToShell sequence.
        from ..toolbox.events import ProcessKilled
        if isinstance(exc, ProcessKilled):
            raise
        log.exception("PPC import %s:%s raised", info.library, info.name)
        return 0
    if _trace_enabled():
        print(f"PPCRESULT {info.library}:{info.name} -> {result}", flush=True)
    return None if result is None else result & 0xFFFFFFFF
