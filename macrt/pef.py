"""
Preferred Executable Format (PEF) loader for PowerPC CFM applications.

PEF is the executable format used by PowerPC Mac applications (System 7.1.2
through Mac OS 9).  A PEF container is typically stored in a file's data
fork and begins with the magic "Joy!peff".  It contains:

- A header identifying the architecture and format version
- A section table describing code, data, and other sections
- A loader section with import/export information and the main entry point

This module parses PEF containers and materializes their sections into
guest memory.  CFM import binding and fragment preparation are stubbed:
imported symbols are resolved to zero, which is sufficient for
applications that don't actually call external libraries.

Reference: Inside Macintosh: PowerPC System Software (1994), chapter 2;
ROMAW's synppc loader/pef.rs; Systemless's src/systems/macintosh/loader/pef.rs.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Callable

PEF_MAGIC = b"Joy!peff"

PEF_HEADER_SIZE = 48
PEF_SECTION_HEADER_SIZE = 28
PEF_LOADER_HEADER_SIZE = 56
PEF_IMPORTED_LIBRARY_SIZE = 24
PEF_IMPORTED_SYMBOL_SIZE = 4
PEF_RELOCATION_HEADER_SIZE = 12

SECTION_KIND_CODE = 0
SECTION_KIND_UNPACKED_DATA = 1
SECTION_KIND_PATTERN_DATA = 2
SECTION_KIND_CONSTANT = 3
SECTION_KIND_LOADER = 4
SECTION_KIND_DEBUG = 5
SECTION_KIND_EXECUTABLE_DATA = 6


class PefError(Exception):
    """Raised when a PEF container is invalid or cannot be loaded."""


@dataclass
class PefHeader:
    """Parsed 40-byte PEF container header."""

    architecture: bytes        # 4 bytes: '68k ' or 'ppc '
    format_version: int
    section_count: int
    instantiated_section_count: int
    section_header_offset: int
    checker_offset: int
    checker_size: int
    loader_section_offset: int
    loader_section_size: int
    initial_offset_to_globals: int
    global_constants_section: int
    global_constants_offset: int
    section_name_length: int
    section_name_offset: int


@dataclass
class PefSection:
    """One entry from the PEF section header table."""

    name_offset: int
    default_address: int
    total_size: int
    unpacked_size: int
    packed_size: int
    container_offset: int
    section_kind: int
    share_kind: int
    alignment: int

    @property
    def kind_name(self) -> str:
        return {
            SECTION_KIND_CODE: "code",
            SECTION_KIND_UNPACKED_DATA: "unpacked_data",
            SECTION_KIND_PATTERN_DATA: "pattern_data",
            SECTION_KIND_CONSTANT: "constant",
            SECTION_KIND_LOADER: "loader",
            SECTION_KIND_DEBUG: "debug",
            SECTION_KIND_EXECUTABLE_DATA: "executable_data",
        }.get(self.section_kind, f"unknown({self.section_kind})")


@dataclass
class PefLoaderHeader:
    """Parsed 56-byte loader section header."""

    main_section: int
    main_offset: int
    init_section: int
    init_offset: int
    term_section: int
    term_offset: int
    imported_library_count: int
    imported_library_offset: int
    imported_symbol_count: int
    imported_symbol_offset: int
    section_relocation_count: int
    section_relocation_offset: int
    code_relocation_count: int
    code_relocation_offset: int
    import_stub_section: int
    import_stub_offset: int
    import_stub_size: int
    section_lo_reloc_count: int
    section_lo_reloc_offset: int
    code_lo_reloc_count: int
    code_lo_reloc_offset: int


class PefContainer:
    """A parsed PEF container, ready to be loaded into guest memory."""

    def __init__(self, data: bytes):
        self.data = data
        self.header: PefHeader | None = None
        self.sections: list[PefSection] = []
        self.loader: PefLoaderHeader | None = None
        self._parse()

    def _parse(self) -> None:
        """Parse the PEF header, section table, and loader section."""
        if len(self.data) < 8 or self.data[:8] != PEF_MAGIC:
            raise PefError("not a PEF container (missing 'Joy!peff' magic)")

        if len(self.data) < PEF_HEADER_SIZE:
            raise PefError("PEF container too short for header")

        # Parse header
        (arch, fmt_ver, sec_count, inst_sec_count,
         sec_hdr_off, chk_off, chk_size,
         loader_off, loader_size,
         init_globals, glob_const_sec, glob_const_off,
         sec_name_len, sec_name_off) = struct.unpack_from(
            ">4sIHHIIIIIIIIHH", self.data, 8)

        self.header = PefHeader(
            architecture=arch,
            format_version=fmt_ver,
            section_count=sec_count,
            instantiated_section_count=inst_sec_count,
            section_header_offset=sec_hdr_off,
            checker_offset=chk_off,
            checker_size=chk_size,
            loader_section_offset=loader_off,
            loader_section_size=loader_size,
            initial_offset_to_globals=init_globals,
            global_constants_section=glob_const_sec,
            global_constants_offset=glob_const_off,
            section_name_length=sec_name_len,
            section_name_offset=sec_name_off,
        )

        # Parse section headers
        off = self.header.section_header_offset
        for _ in range(self.header.section_count):
            if off + PEF_SECTION_HEADER_SIZE > len(self.data):
                raise PefError("PEF section table extends past end of container")
            (name_off, def_addr, total_size, unpacked_size, packed_size,
             cont_off, kind, share, align) = struct.unpack_from(
                ">IIIIIIBBBx", self.data, off)
            self.sections.append(PefSection(
                name_offset=name_off,
                default_address=def_addr,
                total_size=total_size,
                unpacked_size=unpacked_size,
                packed_size=packed_size,
                container_offset=cont_off,
                section_kind=kind,
                share_kind=share,
                alignment=align,
            ))
            off += PEF_SECTION_HEADER_SIZE

        # Parse loader section
        if self.header.loader_section_offset != 0:
            loader_data = self.data[self.header.loader_section_offset:]
            if len(loader_data) < PEF_LOADER_HEADER_SIZE:
                raise PefError("PEF loader section too short")
            (main_sec, main_off, init_sec, init_off,
             term_sec, term_off, import_lib_count,
             import_lib_off, import_sym_count, import_sym_off,
             sec_reloc_count, sec_reloc_off,
             code_reloc_count, code_reloc_off,
             import_stub_sec, import_stub_off, import_stub_size,
             sec_lo_reloc_count, sec_lo_reloc_off,
             code_lo_reloc_count, code_lo_reloc_off) = struct.unpack_from(
                ">IIIIIIIIIIIIIIIIII", loader_data, 0)
            self.loader = PefLoaderHeader(
                main_section=main_sec,
                main_offset=main_off,
                init_section=init_sec,
                init_offset=init_off,
                term_section=term_sec,
                term_offset=term_off,
                imported_library_count=import_lib_count,
                imported_library_offset=import_lib_off,
                imported_symbol_count=import_sym_count,
                imported_symbol_offset=import_sym_off,
                section_relocation_count=sec_reloc_count,
                section_relocation_offset=sec_reloc_off,
                code_relocation_count=code_reloc_count,
                code_relocation_offset=code_reloc_off,
                import_stub_section=import_stub_sec,
                import_stub_offset=import_stub_off,
                import_stub_size=import_stub_size,
                section_lo_reloc_count=sec_lo_reloc_count,
                section_lo_reloc_offset=sec_lo_reloc_off,
                code_lo_reloc_count=code_lo_reloc_count,
                code_lo_reloc_offset=code_lo_reloc_off,
            )

    def code_sections(self) -> list[PefSection]:
        """Return sections that contain executable code."""
        return [s for s in self.sections
                if s.section_kind == SECTION_KIND_CODE]

    def loader_section_data(self) -> bytes:
        """Return the raw bytes of the loader section, or empty bytes."""
        if self.loader is None:
            return b""
        if self.header is None:
            return b""
        off = self.header.loader_section_offset
        size = self.header.loader_section_size
        return self.data[off:off + size]

    def entry_point(self) -> int:
        """The main entry point address, or 0 if not specified."""
        if self.loader is None:
            return 0
        return self.loader.main_offset


class PefLoader:
    """Loads a PEF container into guest memory.

    ``cpu`` is the PowerPC CPU core (for memory access).  ``dispatch`` is
    the trap dispatcher (for handling system calls made by imported
    library stubs).

    CFM import binding is stubbed: imported symbols resolve to address 0,
    which will cause a system error if the application actually calls them.
    This is sufficient for applications that are self-contained or only
    use traps directly.
    """

    def __init__(self, cpu, dispatch=None):
        self.cpu = cpu
        self.dispatch = dispatch
        self.import_stubs: dict[int, int] = {}   # stub address -> import index

    def load(self, container: PefContainer, base_address: int = 0) -> int:
        """Load the container into guest memory at ``base_address``.
        Returns the main entry point address (guest address)."""
        # Load all sections
        for section in container.sections:
            self._load_section(container, section, base_address)

        # Compute entry point
        entry = container.entry_point()
        if entry != 0:
            entry += base_address

        return entry

    def _load_section(self, container: PefContainer, section: PefSection,
                      base_address: int) -> None:
        """Load one section into guest memory."""
        data_start = section.container_offset
        data_end = data_start + section.packed_size
        section_data = container.data[data_start:data_end]

        # Pad to unpacked size if packed size is smaller
        if len(section_data) < section.unpacked_size:
            section_data = section_data + b"\x00" * (
                section.unpacked_size - len(section_data))

        dest = section.default_address + base_address
        self.cpu.mem.write(dest, section_data[:section.unpacked_size])

        # If this is the loader section, parse imports and set up stubs
        if section.section_kind == SECTION_KIND_LOADER and container.loader:
            self._setup_import_stubs(container, section, base_address)

    def _setup_import_stubs(self, container: PefContainer,
                            section: PefSection, base_address: int) -> None:
        """Set up import stubs for CFM imports.

        Each imported symbol gets a stub in guest memory that, when called,
        dispatches to the trap handler with an appropriate error.  This is
        a stub: real CFM would resolve symbols against shared libraries.
        """
        loader = container.loader
        if loader.imported_symbol_count == 0:
            return

        # Import stubs are placed in the import stub section
        stub_sec = loader.import_stub_section
        if stub_sec < 0 or stub_sec >= len(container.sections):
            return
        stub_section = container.sections[stub_sec]
        stub_base = stub_section.default_address + base_address

        # Each import stub is 4 bytes (a branch to the dispatch handler)
        sym_off = loader.imported_symbol_offset
        for i in range(loader.imported_symbol_count):
            sym_entry_off = sym_off + i * PEF_IMPORTED_SYMBOL_SIZE
            if sym_entry_off + PEF_IMPORTED_SYMBOL_SIZE > len(container.data):
                break
            # The symbol entry is just a 4-byte name offset into the
            # import library's name table; we don't parse names here.
            stub_addr = stub_base + i * 4
            self.import_stubs[stub_addr] = i

            # Write a branch instruction that will dispatch to the trap
            # handler.  On PowerPC, we use an unconditional branch to a
            # small stub that loads the import index and calls the trap
            # dispatcher.  For now, just write a branch to 0 (will fault).
            self.cpu.mem.w32(stub_addr, 0x48000000)  # branch to 0 (placeholder)

    def resolve_symbol(self, stub_address: int) -> int:
        """Resolve an import stub address to a symbol index.

        Returns the symbol index, or -1 if the address is not an import
        stub.
        """
        return self.import_stubs.get(stub_address, -1)


def data_fork_is_pef(data: bytes) -> bool:
    """Return True if ``data`` begins with the PEF magic 'Joy!peff'."""
    return len(data) >= 8 and data[:8] == PEF_MAGIC


__all__ = [
    "PefError",
    "PefHeader",
    "PefSection",
    "PefLoaderHeader",
    "PefContainer",
    "PefLoader",
    "data_fork_is_pef",
    "PEF_MAGIC",
    "SECTION_KIND_CODE",
    "SECTION_KIND_LOADER",
]
