"""
Mixed Mode Manager: 68k/PowerPC transitions.

Inside Macintosh: PowerPC System Software (1994), pp. 2-4--2-12.

A routine descriptor tells the caller which ISA (instruction set
architecture) the routine uses: 68k or PowerPC.  When the caller's ISA
differs from the callee's, a mode switch occurs: the caller's CPU state
is saved, the other CPU is activated, arguments are marshaled according
to the ProcInfo calling convention, the routine runs, and the caller's
state is restored.

Routine descriptor (16 bytes):

    Offset 0:   ProcInfo (4 bytes)  - calling convention, parameter sizes
    Offset 4:   ISA (1 byte)        - 0x00 = 68k, 0xFF = PowerPC
    Offset 5:   reserved (3 bytes)
    Offset 8:   Address (4 bytes)   - entry point or trap word

Fat routine descriptor (multiple entries):

    Offset 0:   count - 1 (2 bytes)
    Offset 2:   version (2 bytes)
    Offset 4:   first routine descriptor (16 bytes)
    ... more entries ...

ProcInfo (Inside Macintosh: PowerPC System Software, pp. 2-14--2-20):

    Bits 0-3:   Calling convention (0=Pascal stack, 1=C stack, 2=register)
    Bits 4-7:   Result size (0=None, 1=Byte, 2=Word, 4=Long)
    Bits 8-13:  Stack parameter sizes (2 bits each, up to 6 params)
    Bits 14-15: Reserved
    Bits 16-21: Register parameter sizes (2 bits each, up to 3 params)
    Bits 22-31: Reserved
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, TYPE_CHECKING

if TYPE_CHECKING:
    from .ppc.cpu import CPU

log = logging.getLogger("macrt.mixed_mode")

# ISA values in routine descriptors
ISA_68K = 0x00
ISA_POWERPC = 0xFF

# ProcInfo calling conventions
CONV_PASCAL_STACK = 0
CONV_C_STACK = 1
CONV_REGISTER = 2

# ProcInfo result sizes
RESULT_NONE = 0
RESULT_BYTE = 1
RESULT_WORD = 2
RESULT_LONG = 4


@dataclass
class RoutineDescriptor:
    """A parsed routine descriptor.

    proc_info:    the raw ProcInfo word
    isa:          ISA_68K or ISA_POWERPC
    address:      the routine's entry point (68k address or PPC address)
    fat:          whether this is a fat descriptor (multiple entries)
    """

    proc_info: int
    isa: int
    address: int
    fat: bool = False


def parse_routine_descriptor(mem_read32, address: int) -> RoutineDescriptor | None:
    """Parse a routine descriptor at ``address`` in guest memory.

    ``mem_read32`` is a callable that reads a 32-bit big-endian value
    from a guest address.  Returns None if the descriptor is invalid
    (e.g. an unknown ISA).
    """
    try:
        proc_info = mem_read32(address)
        isa = mem_read32(address + 4) & 0xFF
        routine_addr = mem_read32(address + 8)
    except Exception:
        return None

    # Check for a fat descriptor: first word is count-1, second is version
    count_minus_1 = mem_read32(address) >> 16  # high word of proc_info
    version = mem_read32(address + 2) >> 16    # high word at +2

    # A fat descriptor has count-1 in the high word of proc_info and
    # version 1 in the high word of the next field
    is_fat = False
    if count_minus_1 > 0 and version == 1:
        is_fat = True
        # Use the first entry
        proc_info = mem_read32(address + 4)
        isa = mem_read32(address + 8) & 0xFF
        routine_addr = mem_read32(address + 12)

    if isa not in (ISA_68K, ISA_POWERPC):
        return None

    return RoutineDescriptor(
        proc_info=proc_info,
        isa=isa,
        address=routine_addr,
        fat=is_fat,
    )


def proc_info_calling_convention(proc_info: int) -> int:
    """The calling convention from a ProcInfo word."""
    return proc_info & 0xF


def proc_info_result_size(proc_info: int) -> int:
    """The result size code from a ProcInfo word."""
    return (proc_info >> 4) & 0xF


def proc_info_stack_param_count(proc_info: int) -> int:
    """The number of stack parameters (each 2 bits, up to 6)."""
    count = 0
    for i in range(6):
        size = (proc_info >> (8 + i * 2)) & 0x3
        if size == 0:
            break
        count += 1
    return count


class MixedModeManager:
    """Manages 68k/PowerPC mode transitions.

    ``cpu_68k`` and ``cpu_ppc`` are the two CPU cores.  ``dispatch`` is
    the trap dispatcher for handling system calls made from either CPU.
    """

    def __init__(self, cpu_68k: CPU, cpu_ppc: CPU, dispatch):
        self.cpu_68k = cpu_68k
        self.cpu_ppc = cpu_ppc
        self.dispatch = dispatch

    def enter_routine(self, cpu: "CPU", descriptor_address: int) -> int | None:
        """Enter a routine via its routine descriptor.

        ``cpu`` is the CPU currently running.  ``descriptor_address`` is
        the guest address of the routine descriptor.  Returns the
        routine's result, or None to stop the application.

        If the descriptor's ISA matches ``cpu``'s architecture, the
        routine is called directly.  If it differs, a mode switch
        occurs: ``cpu``'s state is saved, the other CPU runs the
        routine, and ``cpu``'s state is restored.
        """
        # For now, we need a memory read function.  CPUs expose it via
        # cpu.mem.r32(addr).
        def mem_read32(addr: int) -> int:
            return cpu.mem.r32(addr)
        desc = parse_routine_descriptor(mem_read32, descriptor_address)
        if desc is None:
            log.warning("invalid routine descriptor at $%08X", descriptor_address)
            return -4  # paramErr

        current_isa = ISA_POWERPC if isinstance(cpu, type(self.cpu_ppc)) else ISA_68K

        if desc.isa == current_isa:
            # Same ISA: call directly.  Set PC to the entry point and
            # let the CPU run until the next trap or return.
            cpu.pc = desc.address
            return None  # caller will resume the CPU

        # Different ISA: mode switch
        log.info(
            "mixed mode switch: %s -> %s at $%08X, routine at $%08X",
            "PowerPC" if current_isa == ISA_POWERPC else "68k",
            "PowerPC" if desc.isa == ISA_POWERPC else "68k",
            descriptor_address,
            desc.address,
        )
        return self._switch_isa(cpu, desc)

    def _switch_isa(self, from_cpu: CPU, desc: RoutineDescriptor) -> int | None:
        """Switch ISA from ``from_cpu`` to the other CPU and run the
        routine at ``desc.address``."""
        if desc.isa == ISA_POWERPC:
            to_cpu = self.cpu_ppc
        else:
            to_cpu = self.cpu_68k

        # Save from_cpu state
        saved_state = self._save_cpu_state(from_cpu)

        # Set up to_cpu
        to_cpu.pc = desc.address

        # For now, just set the PC and return None to let the caller
        # resume the other CPU.  A full implementation would marshal
        # arguments according to ProcInfo and run to completion.
        # The caller is responsible for switching back when the other
        # CPU stops.
        return None  # caller switches to to_cpu

    def _save_cpu_state(self, cpu: "CPU") -> dict:
        """Save enough CPU state to restore later.  Handles both PPC and
        68k CPUs, which have different register layouts."""
        state: dict = {"pc": cpu.pc}
        if hasattr(cpu, "r"):
            # PPC CPU: r0-r31, LR, CTR, XER, MSR, CR0-CR7
            state["r"] = [cpu.r(n) for n in range(32)]
            state["lr"] = cpu.lr
            state["ctr"] = cpu.ctr
            state["xer"] = cpu.xer
            state["msr"] = cpu.msr
            state["cr"] = [cpu.cr(n) for n in range(8)]
        else:
            # 68k CPU: D0-D7, A0-A7, PC, SR
            state["d"] = [cpu.d(n) for n in range(8)]
            state["a"] = [cpu.a(n) for n in range(8)]
            state["sr"] = cpu.sr
        return state

    def _restore_cpu_state(self, cpu: "CPU", state: dict) -> None:
        """Restore CPU state previously saved with _save_cpu_state."""
        cpu.pc = state["pc"]
        if hasattr(cpu, "r"):
            for n in range(32):
                cpu.set_r(n, state["r"][n])
            cpu.set_lr(state["lr"])
            cpu.set_ctr(state["ctr"])
            cpu.set_xer(state["xer"])
            cpu.set_msr(state["msr"])
            for n in range(8):
                cpu.set_cr(state["cr"][n], n)
        else:
            for n in range(8):
                cpu.set_d(n, state["d"][n])
                cpu.set_a(n, state["a"][n])
            cpu.sr = state["sr"]


__all__ = [
    "MixedModeManager",
    "RoutineDescriptor",
    "parse_routine_descriptor",
    "proc_info_calling_convention",
    "proc_info_result_size",
    "proc_info_stack_param_count",
    "ISA_68K",
    "ISA_POWERPC",
]
