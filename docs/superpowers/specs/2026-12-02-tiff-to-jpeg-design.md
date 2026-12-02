# TIFF to JPEG batch conversion — design

## Intent and why
The Photo DB (`D:\Foto DB`) holds single-page TIFF scans. The user wants JPEGs (quality 95, same pixel size) with all
metadata kept, and the TIFF originals moved out of the photo tree into a mirror folder tree, so the library holds JPEGs only.

## Goals
- Find `.tif`/`.tiff` (any case) recursively under `--root` (default `D:\Foto DB`).
- Convert each to 8-bit RGB JPEG, quality 95, same width and height, saved beside the TIFF as `<name>.jpg`.
- Keep all metadata: EXIF, IPTC, XMP (face regions, tags), ICC profile, and descriptions/captions
  (`ImageDescription`, `Caption-Abstract`, `XMP-dc:Description`).
- Move the TIFF to `--dest` (default `D:\Foto DB TIFF originals`) keeping its path relative to root.

## Non-goals
Multi-page TIFFs (user has none), reindexing genea, JPEG-to-TIFF, resizing.

## Anti-goals
Losing a caption or face region; deleting or overwriting an original; moving a TIFF whose JPEG was not verified.

## Constraints
Pillow (already a dependency) for pixels; ExifTool (installed) for metadata; Python >= 3.12; Windows paths.

## Approaches
1. Pillow + ExifTool (chosen): exact metadata copy, verifiable.
2. Pillow only: drops XMP face regions and many tags. Rejected.
3. ImageMagick: can alter metadata, harder to verify. Rejected.

## Decisions (user approved 2026-12-02)
Per TIFF: skip if the `.jpg` exists; convert; `exiftool -tagsFromFile src -all:all -icc_profile`; verify (opens, same size,
description fields equal, face regions present when the TIFF had them); move TIFF, never overwriting; on failure delete the
partial JPEG, keep the TIFF, log, continue. `--dry-run`, log file, summary, non-zero exit on any failure.
Stop with an install hint if ExifTool is missing. The destination default is my call (user gave no root); `--dest` overrides it.

## Left to the builder
Log file name and location, exiftool invocation details, orientation-tag handling.
