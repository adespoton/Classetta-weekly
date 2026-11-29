"""FinderInfo flag names for the item information pane."""

FLAG_DESCRIPTORS = (
    (0x8000, "Locked — the file cannot be renamed, moved or deleted"),
    (0x4000, "Invisible — hidden from Finder listings"),
    (0x2000, "Bundle bit — resource fork uses a bundle structure"),
    (0x1000, "System file — reserved for the system"),
    (0x0800, "Printed — use the print-inhibited flag (classic Mac)"),
    (0x0400, "Has custom icon — ICON resource in the resource fork"),
    (0x0200, "Stationery — opening creates a new document"),
    (0x0100, "Name locked — the Finder cannot rename it"),
    (0x0080, "Has bundle — BNDL resource declares document types"),
    (0x0040, "Invisible alias target — hidden in Finder views"),
    (0x0020, "Alias file — resolves to another item"),
    (0x0010, "Extended attribute — reserved for the Finder"),
    (0x0008, "Shared — may be accessed by multiple users"),
    (0x0004, "No writes — the file is read-only"),
    (0x0002, "Has been inited — Finder initialised the desktop entry"),
    (0x0001, "Reserved — low Finder flag bit"),
)


def describe(flags: int) -> list[str]:
    """Human-readable descriptions of every set Finder flag bit."""
    return [text for bit, text in FLAG_DESCRIPTORS if flags & bit]
