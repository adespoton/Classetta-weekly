# macrt to-do list

Gaps found while running real-world software under macrt, each with a
test sample. Samples are referenced by archive/file name; the binaries
themselves are third-party and are not committed here.

## Fixed

- [x] **Lo3Bytes must always be `$00FFFFFF`.** Lowmem `$31A` held the
  addressing-mode mask (`$FFFFFFFF` on 32-bit models), so code that
  ANDs a resource reference entry's attributes-and-offset long with
  Lo3Bytes to get the 24-bit file offset kept the attributes byte in
  the offset. AppWare's `_ResourceStub` patch does exactly this, so
  every ADCR-compressed segment load read at a wild file position
  (`eofErr`, then segment loader error 15).
  Sample: Adventure Creator 2.0 (`Adventure_Creator_2.0.sit`, Garden
  mirror) — fails to launch before the fix, reaches its installer
  dialog after. Regression test:
  `test_lo3bytes_is_the_24_bit_mask_on_a_32_bit_machine`.

- [x] **`--dump-volume` loses installer-filled volumes.**
  `write_volume` serialised to a fixed 4MB image and raised
  `OutOfSpaceError` when an installer had filled the volume past
  that. It now doubles the image size until machfs can hold
  everything.
  Sample: Adventure Creator 2.0 installed onto an 8MB boot volume
  (4376K installed). Regression test:
  `test_dump_grows_past_the_default_image_size`.

## Open

- [ ] **Survey `one` does not pick up an AppleDouble `._` sidecar.**
  Given the data-fork file plus its `._` resource-fork sidecar, the
  app fails with segment loader error 15 (`CODE 1 isn't in the
  application`); the same app as a hand-built MacBinary launches.
  Sample: Adventure Creator 2.0 extracted as
  `Adventure Creator 2.0` + `._Adventure Creator 2.0`
  (from `Adventure_Creator_2.0.sit`).

- [ ] **BSNG host mouse clicks on Random/Calculate do not dispatch**
  under survey. Keyboard activation (`K Return` for Calculate)
  works; the Random button has no proven GUI trigger, so plugin
  random generation is only exercised host-side.
  Sample: BSNG 2.6 with a `SNpl`/`BSNG` plugin loaded (e.g. the
  PowerLisp plugin, code `PARIS`).
