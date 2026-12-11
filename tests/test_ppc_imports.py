"""PowerPC CFM import binding: runtime symbol lookup (FindSymbol)."""

import struct
from types import SimpleNamespace

from macrt.pef import PefImportedSymbol
from macrt.ppc.imports import (DATA_SYMBOL_SIZE, ImportInfo, _find_symbol,
                               _load_cppc_fragment, _te_update,
                               build_import_space, dispatch_import,
                               import_space_size)


class _Mem:
    def __init__(self):
        self.words = {}

    def w32(self, addr, value):
        self.words[addr] = value & 0xFFFFFFFF

    def r32(self, addr):
        return self.words.get(addr, 0)


class _Heap:
    def __init__(self):
        self.at = 0x10000

    def new_ptr(self, size, clear=False):
        at = self.at
        self.at += (size + 15) & ~15
        return at


class _Cpu:
    def __init__(self, regs):
        self.regs = regs

    def r(self, n):
        return self.regs.get(n, 0)


def _runner(name="__gSLMGlobal"):
    mem = _Mem()
    proc = SimpleNamespace(heap=_Heap(), ppc_stub_map={}, ppc_toc_base=0x5000)
    t = SimpleNamespace(mem=mem, process=proc, str255=lambda p: name)
    cpu = _Cpu({3: 1, 4: 0x2000, 5: 0x3000})       # connID, name, out-pointer
    return t, cpu, mem, proc


def test_find_symbol_hands_back_storage_for_a_data_symbol():
    """RealPlayer G2 looks up __gSLMGlobal and dispatches methods
    through its fields (+0x10, +0x74): failing the lookup left it
    branching through an unwritten out-pointer (PC 4).  It gets a
    heap block whose words are all one stub descriptor, so those
    dispatches are clean no-op returns and plain writes land in RAM."""
    t, cpu, mem, proc = _runner()
    assert _find_symbol(t, cpu) == 0
    block = mem.r32(0x3000)
    assert block
    method = mem.r32(block)
    assert method and mem.r32(block + 0x10) == method
    assert mem.r32(block + 0x74) == method
    assert mem.r32(block + 4092) == method
    # Calling through a field's descriptor dispatches by name: unknown
    # method names return 0 rather than faulting.
    stub = mem.r32(method)
    info = proc.ppc_stub_map[stub]
    assert info.name == "__gSLMGlobal#method"
    assert dispatch_import(t, cpu, info) == 0
    # The storage is the app's to initialise, and stable across lookups.
    mem.w32(block + 0x10, 0x1234)
    assert _find_symbol(t, cpu) == 0
    assert mem.r32(0x3000) == block


def test_a_data_import_gets_a_slab_its_fields_fit_in():
    """__gSLMGlobal's fields at +0x10/+0x74 were past the 64 bytes a
    data import got, so writes there landed in the next import."""
    mem = _Mem()
    symbols = [PefImportedSymbol("SLMGlobal", "__gSLMGlobal", 1, False),
               PefImportedSymbol("InterfaceLib", "DrawString", 2, False)]
    space = build_import_space(mem, symbols, 0x5000, 0x10000)
    data, text = space.values
    assert space.infos[0].data_addr == data
    assert text >= data + DATA_SYMBOL_SIZE          # the field at +0x74 fits
    assert space.end <= 0x10000 + import_space_size(symbols)


def test_find_symbol_returns_the_static_data_imports_own_storage():
    """One name, one global: FindSymbol for a statically imported data
    symbol hands back the storage the relocation bound it to, not a
    second synthesized block."""
    mem = _Mem()
    symbols = [PefImportedSymbol("SLMGlobal", "__gSLMGlobal", 1, False)]
    space = build_import_space(mem, symbols, 0x5000, 0x10000)
    bind = space.values[0]
    proc = SimpleNamespace(heap=_Heap(), ppc_stub_map=dict(space.stub_map),
                           ppc_toc_base=0x5000,
                           ppc_imports={i.name: i for i in space.infos})
    t = SimpleNamespace(mem=mem, process=proc, str255=lambda p: "__gSLMGlobal")
    cpu = _Cpu({3: 1, 4: 0x2000, 5: 0x3000})
    assert _find_symbol(t, cpu) == 0
    assert mem.r32(0x3000) == bind


def test_find_symbol_still_resolves_a_code_symbol_to_a_descriptor():
    t, cpu, mem, proc = _runner("SomeRoutine")
    assert _find_symbol(t, cpu) == 0
    descriptor = mem.r32(0x3000)
    assert descriptor and mem.r32(descriptor + 4) == 0x5000
    stub = mem.r32(descriptor)
    assert proc.ppc_stub_map[stub].name == "SomeRoutine"


class _ByteMem:
    """Bytearray-backed guest RAM for the PEF loader (w32/r32/read/write)."""

    def __init__(self, size=0x40000):
        self.b = bytearray(size)

    def w32(self, addr, value):
        struct.pack_into(">I", self.b, addr, value & 0xFFFFFFFF)

    def r32(self, addr):
        return struct.unpack_from(">I", self.b, addr)[0]

    def read(self, addr, n):
        return bytes(self.b[addr:addr + n])

    def write(self, addr, data):
        self.b[addr:addr + len(data)] = data


def _cppc_container() -> bytes:
    """Minimal PEF: code (blr x8), data holding one entry descriptor
    filled by a transition-vector relocation, loader naming Foo."""
    code = b"\x4e\x80\x00\x20" * 8
    data = bytes(32)
    ops = struct.pack(">H", 0x4600)           # tv run x1: add(code), add(data)
    strings = b"TestLib\x00Foo\x00"
    reloc_at = 56 + 24 + 4 + 12
    strings_at = reloc_at + len(ops)
    loader = struct.pack(
        ">14I",
        1, 0,                # main: data section, offset 0 (descriptor)
        0xFFFFFFFF, 0,       # init: none
        0xFFFFFFFF, 0,       # term: none
        1, 1,                # 1 library, 1 imported symbol
        1,                   # 1 relocation section
        reloc_at, strings_at, strings_at + len(strings), 0, 0)
    loader += struct.pack(">6I", 0, 0, 0, 1, 0, 0)          # TestLib, 1 sym @0
    loader += struct.pack(">I", 0x02000000 | 8)              # Foo: class 2
    loader += struct.pack(">HxxII", 1, 1, 0)                # reloc sec 1, 1 op
    loader += ops + strings
    header = struct.pack(">4s4s4sIIIIIHHI", b"Joy!", b"peff", b"pwpc",
                         1, 0, 0, 0, 0, 3, 2, 0)

    def sec(kind, total, packed, off, align=4):
        return struct.pack(">IIIIIIBBBx", 0, 0, total, total, packed, off,
                           kind, 5, align)

    sections = sec(0, len(code), len(code), 512)
    sections += sec(1, len(data), len(data), 1024)
    sections += sec(4, 0, len(loader), 2048)
    blob = bytearray(2048 + len(loader))
    blob[:len(header)] = header
    blob[40:40 + len(sections)] = sections
    blob[512:512 + len(code)] = code
    blob[1024:1024 + len(data)] = data
    blob[2048:] = loader
    return bytes(blob)


def _cppc_runner():
    mem = _ByteMem()
    upp = 0x1000
    mem.write(upp, struct.pack(">8I", 0xAAFE0700, 0, 0, 0xC5, 0x00010007,
                               32, 0, 0))
    mem.write(upp + 32, _cppc_container())
    heap = _Heap()
    proc = SimpleNamespace(heap=heap, ppc_stub_map={}, ppc_toc_base=0x5000)
    t = SimpleNamespace(mem=mem, process=proc)
    return t, mem, proc, heap, upp


def test_load_cppc_fragment_loads_and_relocates_the_plugin_pef():
    """BSNG hands CallUniversalProc the CPPC buffer itself ($AAFE0700
    header + PEF at +32) as the UPP: the loader must lay the PEF out
    in a heap block, relocate its entry descriptor to real code/TOC,
    and merge the plugin's import stubs into the process stub map."""
    t, mem, proc, heap, upp = _cppc_runner()
    result = _load_cppc_fragment(t, upp)
    assert result is not None
    entry, toc = result
    assert entry == 0x10000                 # code section at the heap block
    assert toc == 0x10020                   # data section follows 32B of code
    assert mem.r32(entry) == 0x4E800020     # relocated blr code is in place
    assert [i.name for i in proc.ppc_stub_map.values()] == ["Foo"]
    # Second call (CalcHit/Cleanup) hits the cache: no second heap block.
    at = heap.at
    assert _load_cppc_fragment(t, upp) == result
    assert heap.at == at


def test_load_cppc_fragment_ignores_a_plain_descriptor_address():
    t, mem, proc, heap, upp = _cppc_runner()
    assert _load_cppc_fragment(t, 0x9000) is None   # zeroed RAM, no magic


def test_te_update_passes_rect_then_handle(monkeypatch):
    """TEUpdate(Rect*, TEHandle): r3 is the rect, r4 the handle. The
    handler used to treat them swapped (handle as a region), making
    every PPC TEUpdate a no-op -- BSNG's edit fields never drew text."""
    import macrt.m68k.glue_textedit as glue
    seen = []
    monkeypatch.setattr(glue, "TEUpdate",
                        lambda t, r, h: seen.append((r, h)))
    t = SimpleNamespace(mem=_Mem(), process=SimpleNamespace())
    cpu = _Cpu({3: 0x388AB4, 4: 0x1AAAD0})
    assert _te_update(t, cpu) == 0
    assert seen == [(0x388AB4, 0x1AAAD0)]
