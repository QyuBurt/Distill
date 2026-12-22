<div align="center">

<img src="distill.png" alt="Distill" width="128">

# Distill

**Your retro and PC game library, in one app.**
Compress disc images, download games and soundtracks, install PC ports, and clean up your collection.

[Rendering and rollback](RENDERING.md) · [Build instructions](BUILD-WINDOWS.md)

</div>

---

## What is Distill?

A Windows desktop app that puts the tools you'd normally run by hand in one place: batch conversion and compression of game dumps, a download manager, native PC ports of console games, an emulator catalog and library organisers. It finds, downloads and updates the command-line tools it needs by itself.

## Download

The normal release process produces these Windows formats. The rendering review bundle lists its actual contents separately.

| File | What it is |
| --- | --- |
| `Distill-portable.zip` | Folder build. Starts fastest and trips antivirus the least. Unzip anywhere and run `Distill.exe`. |
| `Distill.exe` | Single file. Slower to start, since it unpacks itself to a temp folder each time. |

Everything Distill saves lives in one `data` folder next to the `.exe`, so both builds are portable and the program folder stays tidy: `Distill.exe`, `_internal` and `data`. Moving or backing up your setup means copying that one folder. Each release has a `SHA256SUMS.txt` to verify your download. Distill checks GitHub for a newer release on start and offers a one-click update (your `data` folder is never touched).

### What is in `data`

| Folder | Holds | Safe to delete? |
| --- | --- | --- |
| `config` | Settings, saved keys, rules, search history, undo journals | No: this is your setup |
| `recomps` | Installed recomps and emulators, downloaded games, the games library | No |
| `tools` | The command-line tools Distill downloads | Yes, they are fetched again |
| `game_media`, `save_backups`, `torrents`, `keys`, `Watch` | Your media, save backups, torrent copies, key files, the drop folder | No |
| `music` | Resonance: library, kept covers, streamed audio | Covers and audio are re-fetched; the library is not |
| `cache` | Pictures, LaunchBox data, tracker lists | Yes |
| `logs` | Crash and run logs, and the backup made when an older layout was tidied | Yes |

Older versions kept all of this loose beside the `.exe`. The first start of a newer version moves it into `data` by itself and updates the paths saved inside it; `data/logs/migration.log` lists what was moved.

## Features

Here is a short overview of the application.

- **PC Recomps:** a poster grid of native PC ports of console games. Install, update, roll back and play with one click, checked against each project's published checksum. Add your own or bookmark projects to watch.
- **Emulators:** a catalog of about 36 emulators with install, update and launch.
  Ryubing's page lists the public local-wireless lobbies and can host or join a private party from an invite code, checking first that everyone has the same game, update, DLC and mods.
- **Games library:** edit details, covers, discs, screenshots and manuals (read as a book). Fetch missing pictures, drop a folder of box art, back up saves, check library health.
- **Import / export:** RetroArch playlists, Sunshine (Moonlight) entries, and history from LaunchBox or Playnite.
- **Files & Torrents:** a download queue for direct links, archive.org, torrents, debrid services (including TorBox), FTP and video sites (yt-dlp). Page scanning, a watch folder, multi-part unpacking, speed limits and schedules.
- **Distill Resonance:** a music player for game soundtracks. Stream, browse, build a library, playlists and a queue, and save albums. Autoplay keeps YouTube Music songs going with related ones when the queue ends.
- **Convert & compress** and **Organise library** (below).
- **Interface:** dark and light themes, `Ctrl+K` to jump to any page, a compact sidebar, and runs that never lock the window.

### Convert & compress

Batch conversion with verification. Leave *Destination* blank and results are filed into a folder for each platform.

| Page | Does |
| --- | --- |
| **CHD** | CD and DVD images (PS1, PS2, Saturn, Dreamcast, CD-i and more) to CHD, with chdman |
| **CSO** | PSP ISOs to CSO, with maxcso |
| **RVZ** | GameCube and Wii discs to RVZ, with DolphinTool |
| **PS3** | Decrypt PS3 ISOs; keep as ISO, unpack to folders, or both |
| **PS4 PKG** | Unpack PS4 `.pkg` files with each game's updates merged in |
| **PS5 PKG** | Unpack PS5 `.pkg` files, then relink for AnyPS5 or pack for KytyPS5 |
| **Switch** | Compress, decompress and merge NSZ/XCZ; pack Switch 2 dumps into NUP |
| **Xbox** | Repack Xbox and Xbox 360 discs into verified `.xiso`, with xdvdfs |
| **ZAR** | Compress PS4, PS5 and Xbox 360 games and updates into `.zar` archives |

### Organise library

Work through the pages in order. Every change can be previewed first, and every run can be undone.

1. **Fix Names & Discs:** tidy filenames, group multi-disc games, repair playlists and disc images.
2. **Remove Extras & Junk:** leftovers, duplicates and extra releases. Nothing is deleted until you select it and confirm.
3. **Patch ROMs:** apply patches to ROMs.
4. **Sort by System:** put each game in a folder for its console, read from the file itself.
5. **Library Report:** verify against DAT files, check BIOS files, export a searchable web page or spreadsheet. It changes nothing.

## Running from source

Needs Python 3.10 or newer (3.12 or 3.13 for torrent support, since libtorrent has no wheel for the newest versions).

```
pip install -r requirements.txt
python -m distill
```

On Windows you can also double-click `Distill.pyw`.

**API keys are optional.** They only raise rate limits, add artwork or sign you in to a file host, and are managed under **Settings > API keys** (SteamGridDB, RetroAchievements, archive.org, 1fichier, TorBox and other debrid services, Prowlarr, GitHub). They are stored in one file, `data/config/distill_keys.json`, encrypted for your Windows account. You can also set `GITHUB_TOKEN` / `SGDB_API_KEY` as environment variables or use a git-ignored `distill/local_keys.py` (see `local_keys.example.py`). Never put a key you care about in a build you share.

## Development

```
python -m unittest discover -s tests -t .      # window tests need PySide6; skip with DISTILL_SKIP_UI_TESTS=1
build_exe.bat                                  # dist\Distill\Distill.exe + dist\Distill-portable.zip
build_exe.bat onefile                          # dist\Distill.exe
git tag v1.0.1 && git push origin v1.0.1       # GitHub Actions tests, builds and publishes a release with checksums
```

Engine tests run against stand-in command-line tools, so no chdman or DolphinTool is needed. The build runs the tests, then starts the finished program with `--self-test` to prove it launches.

Code layout: the conversion engine, downloader, catalogs and updater are plain Python modules in `distill/`; everything that imports Qt lives in `distill/ui/` (the tests enforce this, and that modules never import each other in a circle).

## Credits

Distill drives these tools and does not reimplement them: chdman (MAME), DolphinTool, maxcso, nscb_rust, nup, hactoolnet, xdvdfs, ZArchive, yt-dlp and ffmpeg. Fonts are Inter, Outfit and JetBrains Mono, used under the SIL Open Font License.
