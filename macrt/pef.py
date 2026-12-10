"""
Preferred Executable Format (PEF) loader for PowerPC CFM applications.

PEF is the executable format used by PowerPC Mac applications (System 7.1.2
through Mac OS 9).  A PEF container is typically stored in a file's data
fork and begins with the magic "Joy!peff".  It contains:

- A 40-byte container header identifying the architecture and format version
- A section table (28-byte headers) starting at offset 40
- A loader section (sectionKind 4) with import/export info and the entry point

This module parses PEF containers and materializes their sections into
guest memory.  CFM import binding and fragment preparation are stubbed:
imported symbols are resolved to zero, which is sufficient for
applications that don't actually call external libraries.

Reference: Inside Macintosh: PowerPC System Software (1994), chapter 8;
ROMAW's synppc loader/pef.rs; Systemless's src/systems/macintosh/loader/pef.rs.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Callable

PEF_MAGIC = b"Joy!peff"

PEF_CONTAINER_HEADER_SIZE = 40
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


def pef_container_offset(data: bytes) -> int:
    """Return the offset of the ``Joy!peff`` magic in ``data``, or -1."""
    return data.find(PEF_MAGIC)


def data_fork_is_pef(data: bytes) -> bool:
    """Return True if ``data`` begins with the PEF magic 'Joy!peff'."""
    return len(data) >= 8 and data[:8] == PEF_MAGIC


@dataclass
class PefHeader:
    """Parsed 40-byte PEF container header."""

    architecture: bytes        # 4 bytes: 'pwpc' for PowerPC CFM
    format_version: int
    date_time_stamp: int
    old_def_version: int
    old_imp_version: int
    current_version: int
    section_count: int
    instantiated_section_count: int
    reserved_a: int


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
    total_imported_symbol_count: int
    reloc_section_count: int
    reloc_instr_offset: int
    loader_strings_offset: int
    export_hash_offset: int
    export_hash_table_power: int
    exported_symbol_count: int


class PefContainer:
    """A parsed PEF container, ready to be loaded into guest memory."""

    def __init__(self, data: bytes):
        """Parse a PEF container whose ``data`` starts at the ``Joy!peff``
        magic (use :func:`pef_container_offset` to locate it in a fork)."""
        self.data = data
        self.header: PefHeader | None = None
        self.sections: list[PefSection] = []
        self.loader: PefLoaderHeader | None = None
        self._parse()

    def _parse(self) -> None:
        """Parse the container header, section table, and loader section."""
        if len(self.data) < 8 or self.data[:8] != PEF_MAGIC:
            raise PefError("not a PEF container (missing 'Joy!peff' magic)")

        if len(self.data) < PEF_CONTAINER_HEADER_SIZE:
            raise PefError("PEF container too short for header")

        # Container header (40 bytes):
        #   tag1(4s) tag2(4s) architecture(4s)
        #   formatVersion(I) dateTimeStamp(I) oldDefVersion(I)
        #   oldImpVersion(I) currentVersion(I)
        #   sectionCount(H) instSectionCount(H) reservedA(I)
        (tag1, tag2, arch,
         fmt_ver, dts, old_def, old_imp, cur,
         sec_count, inst_sec_count, reserved) = struct.unpack_from(
            ">4s4s4sIIIIIHHI", self.data, 0)

        if tag1 != b"Joy!" or tag2 != b"peff":
            raise PefError("not a PEF container (bad container tags)")

        self.header = PefHeader(
            architecture=arch,
            format_version=fmt_ver,
            date_time_stamp=dts,
            old_def_version=old_def,
            old_imp_version=old_imp,
            current_version=cur,
            section_count=sec_count,
            instantiated_section_count=inst_sec_count,
            reserved_a=reserved,
        )

        # Section headers start at offset 40, immediately after the header.
        off = PEF_CONTAINER_HEADER_SIZE
        needed = off + self.header.section_count * PEF_SECTION_HEADER_SIZE
        if needed > len(self.data):
            raise PefError("PEF section table extends past end of container")

        for _ in range(self.header.section_count):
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

        # The loader section is the section with sectionKind 4.  Its contents
        # (at container_offset) hold the 56-byte loader header.
        loader_secs = [s for s in self.sections
                       if s.section_kind == SECTION_KIND_LOADER]
        if loader_secs:
            sec = loader_secs[0]
            loff = sec.container_offset
            if loff + PEF_LOADER_HEADER_SIZE <= len(self.data):
                (main_sec, main_off, init_sec, init_off,
                 term_sec, term_off, import_lib_count,
                 import_lib_off, import_sym_count, import_sym_off,
                 sec_reloc_count, sec_reloc_off,
                 code_reloc_count, code_reloc_off) = struct.unpack_from(
                    ">iiIiiIIIIIIIII", self.data, loff)
                self.loader = PefLoaderHeader(
                    main_section=main_sec,
                    main_offset=main_off,
                    init_section=init_sec,
                    init_offset=init_off,
                    term_section=term_sec,
                    term_offset=term_off,
                    imported_library_count=import_lib_count,
                    total_imported_symbol_count=import_sym_count,
                    reloc_section_count=sec_reloc_count,
                    reloc_instr_offset=sec_reloc_off,
                    loader_strings_offset=import_lib_off,
                    export_hash_offset=import_sym_off,
                    export_hash_table_power=sec_reloc_count,
                    exported_symbol_count=code_reloc_count,
                )

    def code_sections(self) -> list[PefSection]:
        """Return sections that contain executable code."""
        return [s for s in self.sections
                if s.section_kind == SECTION_KIND_CODE]

    def loader_section_data(self) -> bytes:
        """Return the raw bytes of the loader section, or empty bytes."""
        loader_secs = [s for s in self.sections
                       if s.section_kind == SECTION_KIND_LOADER]
        if not loader_secs:
            return b""
        sec = loader_secs[0]
        off = sec.container_offset
        size = sec.packed_size
        return self.data[off:off + size]

    def entry_point(self) -> int:
        """The main entry point offset relative to its section's default
        address, or 0 if not specified.  The loader's ``main_section`` names
        the section holding the main symbol; fall back to the first code
        section when it points at a non-code section (some PEFs record a
        data-section routine descriptor there)."""
        if self.loader is None:
            return 0
        if self.loader.main_section >= 0 and \
           self.loader.main_section < len(self.sections):
            sec = self.sections[self.loader.main_section]
            if sec.section_kind == SECTION_KIND_CODE:
                return sec.default_address + self.loader.main_offset
        code_secs = self.code_sections()
        if code_secs:
            return code_secs[0].default_address
        return 0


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
        # Load all instantiated sections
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

    def _setup_import_stubs(self, base_address: int) -> None:
        """Placeholder for CFM import-stub synthesis.

        macrt resolves every imported symbol to address 0, so no guest
        stubs are needed; an actual call to an imported library faults with
        an address error, matching a missing shared library.
        """
        return

    def resolve_symbol(self, stub_address: int) -> int:
        """Resolve an import stub address to a symbol index.

        macrt synthesizes no import stubs, so every address is unknown.
        """
        return -1


__all__ = [
    "PefError",
    "PefHeader",
    "PefSection",
    "PefLoaderHeader",
    "PefContainer",
    "PefLoader",
    "data_fork_is_pef",
    "pef_container_offset",
    "PEF_MAGIC",
    "SECTION_KIND_CODE",
    "SECTION_KIND_LOADER",
]
