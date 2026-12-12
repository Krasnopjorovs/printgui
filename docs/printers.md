# Printers and print quality

printgui talks raw ESC/POS over TCP (port 9100) and sends everything as 1-bit raster images. That way photos, any script the fonts cover, QR codes and layout all look the same on every printer.

## Which printers work

- **Any ESC/POS receipt printer with a network port that accepts raw data on port 9100.** That covers most 80 mm and 58 mm "POS" printers: Epson TM series, Xprinter, Rongta, HPRT, and the many unbranded "POS-80" models.
- **The printer must understand `GS v 0` raster images.** Almost all do. If yours prints rows of garbage characters instead of pictures, set `PRINT_MODE=column`, which uses the older `ESC *` command.
- **The cutter is driven with `GS V 66 0`,** feed to the cutter and cut. Without a cutter, set `"cut": false` (or untick **Cut**), and printgui feeds the paper to the tear bar instead.
- **58 mm printers:** set `PAPER_DOTS=384`.

Developed and tested with an unbranded 80 mm network printer (203 dpi, auto-cutter, sold as "POS-80").

## The test strip

**Test strip** in the web page (or `POST /api/v1/test`) prints about 19 cm:

- **A–D:** the same patch sent at full speed, 80, 50 and 30 mm/s. Each patch has a gradient, thin lines and small text.
- **E–F:** the Epson commands for slower printing and lighter printing. Printers that do not know these commands print the same as A.
- **A gray scale from 0 to 100 %.** It shows where dark tones start to merge into solid black.

Pick the sharpest patch that has no horizontal bands and set `PRINT_SPEED` to its speed.

## Quirks printgui works around

### Bands every few millimetres

If data arrives in bursts, the printer prints what it has and stops. The head then cools down and the motor restarts, and every restart leaves a light band. printgui never pauses between strips. Either it streams as fast as the printer accepts data (`PRINT_SPEED=0`; TCP holds printgui back when the printer's buffer is full), or it feeds small 1 mm strips at a steady rate (`PRINT_SPEED` > 0).

### Soft, blurry photos

At full speed the head has no time to cool down between lines, so dots spread and merge, especially in dark areas. A steady lower `PRINT_SPEED` gives crisper pictures. Use the test strip to find the right value for your printer and paper.

### The end of the job is lost

Many printers send status bytes back without being asked. A program that never reads them and closes the connection makes Linux send a TCP reset instead of a normal close. On a reset the printer throws away whatever it has not printed yet, and that includes the cut. printgui reads everything the printer sends. It waits until the printer has acknowledged every byte, and only then closes the connection cleanly.

### The cut happens at the start of the next job

Some network boards hand data to the print engine only when new data arrives. If the head is still busy when the last bytes come in, the end of the job (and the cut) waits on the board until the next job starts. printgui keeps the connection open after each job and sends a NUL byte (which ESC/POS ignores) every 0.2 s until the head should be done. The timing is controlled by these two settings:

- **`MIN_PRINT_SPEED`** (40 mm/s): a pessimistic guess of how fast the printer prints. A lower value waits longer.
- **`NUDGE_SECONDS`** (2.5 s): extra time added after that.

If the cut still comes late, lower `MIN_PRINT_SPEED`.

## Photos

The web page and the API process photos in the same steps:

1. Scale to the paper width.
2. Invert images with a dark background (`invert: auto`).
3. Stretch the contrast.
4. Apply brightness and contrast.
5. Lighten the midtones with gamma (default 1.4), because thermal paper prints them too dark, and turn near-white into pure paper white.
6. Sharpen.
7. Dither to black and white.

Pick the dither that suits the picture:

| dither | good for |
|---|---|
| `fs` (Floyd–Steinberg) | photos, smooth gradients |
| `atkinson` | lighter, crisper photos; often the best choice on thermal paper |
| `bayer` | a regular pattern, a retro look |
| `threshold` | logos, screenshots of text, line art |

Black-and-white pictures (logos, screenshots) are printed as they are, without dithering, unless you set tone options.
