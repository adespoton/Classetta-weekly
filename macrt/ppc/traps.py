"""
PowerPC trap dispatch: what happens when PowerPC code makes a system call.

Unlike the 68k side, PowerPC Macs don't use A-line traps.  A PowerPC
application makes a system call with the ``sc`` instruction, which
Unicorn reports as exception 8.  The trap number (which Toolbox or OS
routine is being called) is determined from the instruction stream or
from a register, and the call is dispatched to the same Python Toolbox
handlers the 68k side uses.

Mixed Mode routine descriptors carry an ISA field (68k or PowerPC) that
tells the caller which engine to run; see macrt.mixed_mode for the
transition logic.
"""

from __future__ import annotations

import logging
from typing import Callable, TYPE_CHECKING

if TYPE_CHECKING:
    from .cpu import CPU

log = logging.getLogger("macrt.traps.ppc")

# Trap numbers that PowerPC applications commonly use.  These match the
# 68k trap word's low bits: the trap word is 0xA800 | toolbox_trap or
# 0xA000 | os_trap, and the low bits are the same number.
unimpErr = -4


class TrapDispatcher:
    """Dispatches PowerPC system calls (sc instructions) to Python
    Toolbox handlers.

    When the CPU stops on an sc instruction, the runner calls
    ``dispatch`` with the trap word.  The dispatcher looks up the
    handler and calls it with the trap context and arguments.
    """

    def __init__(self):
        self._handlers: dict[int, Callable] = {}
        self._unimplemented: set[int] = set()

    def register(self, trap: int, handler: Callable) -> None:
        """Register ``handler`` for ``trap`` (the low bits of the trap
        word, e.g. 0xA0 for GetNextEvent)."""
        self._handlers[trap & 0x3FF] = handler

    def dispatch(self, cpu: "CPU", trap_word: int) -> int | None:
        """Dispatch trap ``trap_word`` on ``cpu``.  On PowerPC, the trap
        number is passed in r0 (set by the caller before the sc
        instruction), not encoded in the instruction word itself.
        Returns the result to place in r3, or None if the trap should
        stop the application."""
        trap = cpu.r(0) & 0x3FF  # trap number is in r0, low 10 bits
        handler = self._handlers.get(trap)
        if handler is None:
            if trap not in self._unimplemented:
                self._unimplemented.add(trap)
                log.warning("unimplemented PPC trap: 0x%08X (selector 0x%03X)",
                            trap_word, trap)
            return unimpErr
        try:
            return handler(cpu, trap_word)
        except Exception as e:  # noqa: BLE001 - a trap handler must not kill the app
            log.exception("trap handler for 0x%08X raised", trap_word)
            return unimpErr


# The global dispatcher: one per machine, shared by all PowerPC
# applications the way the 68k side's dispatch is shared.
dispatcher = TrapDispatcher()


def trap(trap_word: int):
    """Decorator: register a Python function as the handler for a
    PowerPC trap word, e.g.:

        @trap(0xA970)
        def WaitNextEvent(cpu, trap_word):
            ...

    The function receives the CPU and the trap word, and returns the
    result to place in r3 (or None to stop the application).
    """

    def decorator(handler: Callable) -> Callable:
        dispatcher.register(trap_word, handler)
        return handler

    return decorator


def trap_word_from_instruction(cpu: "CPU", pc: int) -> int | None:
    """Read the instruction at ``pc`` and, if it looks like a trap
    selector placed right after an sc, return its trap word.  Some
    PowerPC code puts the trap number or a routine descriptor pointer
    in the instruction stream after sc; this is a best-effort read.

    Returns None when the instruction doesn't look like a trap
    reference, so the caller can fall back to other conventions
    (e.g. the trap number in r3).
    """
    try:
        op = cpu.read32(pc & 0xFFFFFFFF)
    except Exception:
        return None
    # A trap word placed inline would have the A-line bit set:
    # 0xA000-0xAFFF for OS traps, 0xA800-0xAFFF for toolbox traps.
    if 0xA000 <= (op & 0xFFFF) <= 0xAFFF:
        return op
    # A routine descriptor pointer: a valid address in low memory.
    if op != 0 and op < 0x80000000:
        return op
    return None


__all__ = [
    "TrapDispatcher",
    "dispatcher",
    "trap",
    "trap_word_from_instruction",
    "unimpErr",
]
