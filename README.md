# xemviewdata.library 4.11

A Viewdata / Prestel terminal emulation for Amiga terminal programs that
support the **XEM** (external emulator) plug-in interface, such as Term and
DCTelnet. Connect to a Prestel-style service (for example a Telstar server
over telnet) and pages are drawn the way a real viewdata set draws them.

It is a single 12 KB library, written from scratch from the public
viewdata/Prestel/teletext conventions. It contains no code from any other
viewdata emulator. It runs on a plain 68000 and uses no extra files.

Tested by its author on an A1200 with a Blizzard 1260 under AmigaOS 3.2.3,
using DCTelnet. It should work on AmigaOS 2.0 and later, but that is untested.
See "What was and wasn't tested" below.

## Installation

1. Copy `xemviewdata.library` to `LIBS:` (or wherever your terminal program
   looks for XEM libraries).
2. In your terminal program, choose `xemviewdata.library` as the emulation /
   XEM library (see its own documentation for where that setting is).
3. Connect. The window and font you give the terminal program are used for the
   display.

If you are upgrading, run `Avail FLUSH` (or reboot) first. A library that is
still in memory from an earlier run is used in preference to the new file.
`Version LIBS:xemviewdata.library` tells you which version is on disk.

## Using it

The display is a 40 column x 24 row viewdata page, scaled to fill the window.
Any fixed-width font works. The sharpest result is Topaz 8 with a text area of
320 x 192 pixels (8 x 8 cells), but other sizes work because glyphs are scaled
from the font's own bitmap.

### What it displays

* Alpha colours (red, green, yellow, blue, magenta, cyan, white) and graphics
  colours.
* New background / black background, contiguous and separated mosaics, hold
  graphics, conceal, flash, steady, and double height. Serial attributes take
  up a cell, as on a real set, and follow the usual set-at / set-after rules.
* Attributes arrive as `ESC` + `0x40..0x5F`, or as 8-bit bytes `0x80..0x9F`.
* Cursor control codes: `08 09 0A 0B` (left, right, down, up, wrapping),
  `0C` clear page, `0D` carriage return, `1E` home, `1F row col` positioning,
  `18` clear to end of row, `11` / `14` cursor on / off, `07` bell (the host's
  beep). The cursor is a white block that blinks.
* UK character set: pound sign, fractions, hash and the arrows (shown as
  `< > ^`).

### Flash

Flashing text is visible for 750 ms and blank for 250 ms. The cursor blinks at
the same rate. Flash is driven by a small helper process of its own, so it
works with hosts that never give an emulator a timer tick (DCTelnet is one).
Turn it off in the options if you prefer steady text (the cursor is then
steady too).

### Keys

* **Help** toggles reveal of concealed text.
* **Cursor keys** send the viewdata cursor codes.
* Everything else passes through unchanged, and the host's macro keys work.

Some hosts do not pass key events to emulators. DCTelnet is one, so there the
Help key and the cursor-key mapping do not reach the library. Use
`Options -> Reveal` instead, and DCTelnet's own cursor-key handling.

### Options

The options window is opened from the host (in DCTelnet, the XEM Lib Options
menu):

| Option           | Meaning |
|------------------|---------|
| `Reveal`         | Show concealed text. |
| `Cursor`         | Show the cursor. |
| `Pens(0-7)`      | Pen numbers for black, red, green, yellow, blue, magenta, cyan, white. |
| `Flash`          | Flashing text and cursor blink on or off. |
| `Scroll`         | Off (default): the cursor wraps from the bottom row to the top, as on a Prestel set. On: the page scrolls up instead, as a BBS text screen does. |
| `Show test page` | Writes a built-in test page (colours, mosaics, flash, conceal, double height) into the display, so you can check the setup without a server. |

### Colours

By default the library reads the screen's palette and picks, for each viewdata
colour, the nearest pen. This matters because Workbench's palette is not in
black / red / green / yellow / blue / magenta / cyan / white order. If the
palette cannot be read it falls back to pens 0 to 7. On a screen with few
colours, or an unusual palette, a few colours may be approximate. Set `Pens`
by hand to fix that. A saved `PENS=` setting overrides the automatic choice.

### Using it with a BBS (BBC Mode 7 terminals)

Some bulletin boards, for example BeeBS, offer a "BBC Mode 7" terminal type,
which is the same 40 x 24 teletext display. To use one:

1. Use a **raw** connection, not telnet. In DCTelnet turn on the Raw Connection
   setting. Telnet mode alters bytes in the stream and the pages come out
   garbled.
2. Turn on `Scroll` in the options, so long text (mail, listings) scrolls up
   instead of wrapping onto the top rows. Save the preferences so it is on the
   next time.
3. When the BBS asks for a terminal type, choose BBC Mode 7. Its first menu is
   usually plain ASCII/ANSI, which this library can't interpret; colour codes
   in it show as text such as `36m`.

Not implemented: the BBC's own `VDU` commands (text windows, `VDU 31,x,y`
positioning without the Prestel offset).

### Preferences file

The host can save and load options. The file is one line, for example:

    REVEAL=NO CURSOR=YES PENS=0,1,2,3,4,5,6,7 FLASH=YES SCROLL=NO

Unknown keywords (for example `HSCROLL=` from other viewdata emulators, or
`TELETEXT=` / `DEBUG=` from earlier versions of this library) are ignored, so
an old preferences file will not cause an error.

## What it is doing

* `xemviewdata.library` is an ordinary Amiga library that exports the XEM
  entry points (setup, open / close console, write, options, preferences,
  and so on). The terminal program sends it the bytes received from the
  remote system, and it keeps a 40 x 24 page in memory.
* On each write it updates the page, then repaints only the rows that changed.
  Text is drawn from the host font, scaled to the window. Mosaics are drawn
  with filled rectangles, so no special font is needed.
* For flash it starts a helper process that sleeps on `timer.device` and
  toggles the flashing cells and the cursor. The helper and the host never
  draw at the same time (a semaphore guards all drawing), and the helper is
  stopped when the console closes.
* The page model and renderer (`src/vd_core.c`) do not depend on AmigaOS, so
  the same code is tested on a normal computer as well as on an emulated
  68000.

## Limitations

* Teletext/Prestel box codes (`ESC J`, `ESC K`) are Antiope-only. The Prestel
  terminal specification says Prestel does not use them, so they are shown as
  blank control cells and text inside a "box" is displayed normally.
* Cursor addressing (`1F row col`) is read as 1-based with a `0x40` offset, as
  in the classic viewdata convention.
* Fixed-width fonts only.
* BBS-style scrolling is a whole-page repaint, not a hardware scroll, so very fast
  scrolling on a slow machine can look jerky.
* The arrows and a few other teletext characters are approximated with the
  nearest characters in the Amiga font.

## What was and wasn't tested

Tested:

* **Real hardware:** A1200 (Blizzard 1260), OS 3.2.3, DCTelnet: page drawing,
  colours, flash, the blinking cursor, the options window, the built-in test
  page, a Telstar server and a BBS (BeeBS) in BBC Mode 7 over a raw connection.
* **Engine unit tests (86 checks)** on a normal computer: colours, set-at /
  set-after, mosaics, hold, conceal, flash, double height, cursor.
* **Emulated 68000 run (about 555,000 checks):** the real library file is
  loaded and every entry point is called with Amiga register conventions
  against a fake exec / dos / graphics / keymap. Pixels are compared with the
  native engine for demo pages, odd window sizes and random input.

Not tested: Term, Workbench screens other than the one used above, OS versions
before 3.2.3, and plain 68000 / 68020 machines. Please report anything odd.

## Building from source

You need a cross compiler and Python 3 (no Amiga NDK or SAS/C):

    sudo apt install gcc-m68k-linux-gnu binutils-m68k-linux-gnu python3
    make            # builds xemviewdata.library
    make test       # engine unit tests, on the host
    python3 -m venv .venv && . .venv/bin/activate && pip install amitools machine68k
    make check      # runs the real library in a 68000 emulator

(`make test` needs only a normal `gcc`. A ready-built `xemviewdata.library` is
included in the top-level directory, so you only need the toolchain if you want
to change the code. Rebuilding with `make` produces an identical file.)

Layout:

* `src/vd_core.c`, `src/vd_core.h`: the page model and renderer (portable C).
* `src/xemviewdata.c`: the XEM entry points, the flash helper process and the
  AmigaOS drawing.
* `src/amiga.h`, `src/xem_defs.h`: the few AmigaOS and XEM structures and
  library-call wrappers used (hand-written, no NDK).
* `src/crt.S`, `src/rt.c`, `link.ld`: library startup, register-to-C stubs and
  maths helpers for the 68000.
* `tools/elf2hunk.py`: converts the linked ELF file to an Amiga hunk file.
* `test/`: the engine tests and the emulated-68000 test suite.

## Licence

MIT. See `LICENSE`. In short: free to use, copy, modify and redistribute, with
the licence text kept, and no warranty.

## History

See `CHANGES.md`.
