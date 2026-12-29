# MOUSE: P.I. For Hire

Profile: `games/mouse`, for update 7.0.0. State: menu, intro levels,
several more levels, safe minigames, videos, hub, level map and sound work. The
remaining levels and docked mode are not tested yet.

You need your own dump of the game. The shader pack, `movies.pack` and the
finished title hold game data: never share them.

## movies.pack

The game's textures do not fit in the Switch 1's memory. These scripts read the
dump and write a `movies.pack` with smaller textures and with the videos in
VP9. They never change the dump. Their messages are in German.

They need Python with `UnityPy` and `lz4`, and `ffmpeg` with libvpx. `ROMFS` is
the dump's romfs folder, `WORK` an empty folder with some GB of room:

```bash
# 1. the textures in the .assets files: writes the pack
python3 tools/mouse/mouse_textures.py "$ROMFS" "$WORK/movies.pack"
# 2. the asset bundles, all of them: the script takes their names from a log
(cd "$ROMFS" && find Data -name '*.bundle' | sed 's/.*/romfs: first read of &: 0x0/') > "$WORK/bundles.txt"
python3 tools/mouse/mouse_bundles.py "$ROMFS" "$WORK/bundles.txt" "$WORK/movies.pack"
# 3. the videos
python3 tools/mouse/mouse_videos.py . "$ROMFS" "$WORK/movies.pack" "$WORK/videos"
```

Then set `movie_pack` in `games/mouse/local.ini` to that file. Everything else
is as for any other game (docs/usage.md).

## In the game

Set the game's graphics setting to Performance. The 3D world is drawn at
800x450, text and menus at 1280x720.

Average time between frames, handheld, with the GPU at its stock 461 MHz:

| CPU clock | Levels | Level map |
|---|---|---|
| 1020 MHz (stock) | 38 to 54 ms | not measured |
| 1785 MHz | 33 to 40 ms | 40 to 53 ms |

The GPU is what limits the level map. With the GPU at 768 MHz as well the game
runs at just under 30 fps.

## What the runtime needed for it

- output streams of nn::audio over AudioOut (`src/runtime/audiostream.c`)
- nn::codec's hardware Opus decoder with a manager (`src/runtime/hwopus.c`)
- the VP9 decoder's functions under an older SDK's names (`src/runtime/vdec.c`)
- file reads into uncached GPU memory (`src/runtime/romfs_io.c`)
- a pause of a thread that the runtime has paused itself (`src/runtime/gate.c`)
- up to 4096 ranges in an overlay pack (`include/o2n/romfs.h`)
- Switch 2 services and dialogs that the Switch 1 lacks (`ipc.c`, `s2only.c`)
