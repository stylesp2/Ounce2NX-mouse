# MOUSE: P.I. For Hire

Profile: `games/mouse`, for update 7.0.0. State: menu, intro levels,
several more levels, safe minigames, videos, hub, level map and sound work, also
over long sessions with deaths and level changes. The remaining levels and
docked mode are not tested yet.

You need your own dump of the game. The shader pack, `movies.pack` and the
finished title hold game data: never share them.

## movies.pack

The game's textures do not fit in the Switch 1's memory. These scripts read the
dump and write a `movies.pack` with smaller textures, with the videos in VP9 and
with a lighter setting for the sound engine. They never change the dump. Their
messages are in German.

They need Python with `UnityPy`, `lz4` and `astc-encoder-py`, and `ffmpeg` with
libvpx. `ROMFS` is the dump's romfs folder, `WORK` an empty folder with some GB
of room:

```bash
# 1. the textures in the .assets files: writes the pack
python3 tools/mouse/mouse_textures.py "$ROMFS" "$WORK/step1.pack" --astc
# 2. the asset bundles, all of them: the script takes their names from a log
(cd "$ROMFS" && find Data -name '*.bundle' | sed 's/.*/romfs: first read of &: 0x0/') > "$WORK/bundles.txt"
python3 tools/mouse/mouse_bundles.py --astc "$ROMFS" "$WORK/bundles.txt" "$WORK/step1.pack"
# 3. the videos
python3 tools/mouse/mouse_videos.py . "$ROMFS" "$WORK/step1.pack" "$WORK/videos"
# 4. the Japanese, Korean and Chinese font pictures, 1024 instead of 4096 wide
python3 tools/mouse/mouse_fonts.py "$ROMFS" "$WORK/step1.pack" "$WORK/step2.pack"
# 5. the sound engine's buffers
python3 tools/mouse/mouse_sound.py "$ROMFS" "$WORK/step2.pack" "$WORK/movies.pack"
```

- `--astc` stores the smaller textures as ASTC 6x6: less than half the memory
  of the game's BC3.
- Step 4 is needed in every language, because the game loads these fonts anyway.
  If you play in Japanese, Korean or Chinese, add `2048` to the end of its line
  for sharper text; that takes more memory.
- After step 5 the game computes its sound in blocks of 1024 samples instead of
  512, with 2 instead of 4 of them ahead. No sound is left out.
- A pack from an older version of these scripts still works, but build it again:
  without steps 4 and 5 the big levels need more memory and their sound can
  start to crackle.

Then set `movie_pack` in `games/mouse/local.ini` to that file. Everything else
is as for any other game (docs/usage.md).

## In the game

Set the game's graphics setting to Performance. The 3D world is drawn at
800x450, text and menus at 1280x720. Shadows from lights are off, and the map
that keeps rain out of roofed places is smaller
(`games/mouse/patches/40-shadows-rain.ini`).

Average time between frames, handheld, with the GPU at its stock 461 MHz:

| CPU clock | Levels | Level map |
|---|---|---|
| 1020 MHz (stock) | 38 to 54 ms | not measured |
| 1785 MHz | 33 to 40 ms | 40 to 53 ms |

The table is from before the changes below. The GPU is what limits the level
map; with the GPU at 768 MHz as well it ran at just under 30 fps. With the CPU at
1785 and the GPU at 614 MHz a big late level now holds the limit of 30 fps nearly
all the time (`fps_limit = 30`).

What the latest changes did in that level:

| | Before | Now |
|---|---|---|
| Free memory | runs out, crash | about 500 MiB, never below 270 |
| Sound thread, time per picture, first 8 minutes | 24 to 29 ms | 18 to 22 ms |
| Sound output ran dry | up to 3014 times in 15 minutes and more | never in 37 minutes |

The sound thread's work grows with the time spent in a level. Should a very long
stay there make the sound crackle again, load the last save.

## What the runtime needed for it

- output streams of nn::audio over AudioOut (`src/runtime/audiostream.c`)
- nn::codec's hardware Opus decoder with a manager (`src/runtime/hwopus.c`)
- the VP9 decoder's functions under an older SDK's names (`src/runtime/vdec.c`)
- file reads into uncached GPU memory (`src/runtime/romfs_io.c`)
- a pause of a thread that the runtime has paused itself (`src/runtime/gate.c`)
- shader stages that a game turns off with an empty program are turned off: the
  whip's rope left tessellation on, and the picture froze (`bind_program` in
  `src/runtime/nvn_dk.c`)
- the memory that the game maps itself as lazy memory, so that it can be
  compressed (`own_memory_lazy`, `src/common/ownheap.c`, `src/runtime/gate.c`)
- up to 4096 ranges in an overlay pack (`include/o2n/romfs.h`)
- Switch 2 services and dialogs that the Switch 1 lacks (`ipc.c`, `s2only.c`)
