# Scheduled scripts (copies)

Copies of the scripts that the Windows Task Scheduler runs. The live files are elsewhere, so after changing a
copy here, copy it back (and the other way round).

| Copy | Live file | Task | Runs |
|---|---|---|---|
| `pi-sync.ps1`, `pi-sync.sh` | `C:\Scripts\` | `Pi Sync` (`pi-sync.ps1 -Auto`) | daily 21:00; mirrors `D:\Foto DB` to the Pi and asks Immich to rescan |
| `nightly-gramps.ps1` | `D:\Foto DB\.genea\` | `genea-gramps-nightly` (`-Auto`) | daily 02:00; Gramps Web snapshots of the trees |

`-Auto` makes a run skip itself if an automatic run already finished successfully today (stamp file); without it
a run always goes ahead. Secrets (`C:\Scripts\immich.key`, Gramps passwords) are not part of these copies.
