# Large areas: time, memory and disk

The commands are the same as in the [README](../README.md#try-it). What it took on a 20-core, 62 GB machine shared with other work:

| | Luxembourg | Massachusetts | Germany | Lower 48 states |
|---|---|---|---|---|
| Road segments | 0.26 million | 1.87 million | 17.6 million | 61.9 million |
| Cores used | 4 | 20 | 4 | 4 |
| Download | 0.1 GB, 20 s | 0.5 GB | 4.6 GB, 1 min | 17.5 GB, 5 min |
| `build`: time and memory | 11 s, 1 GB | 16 s, 9 GB | 25 min, 13 GB | 48 min, 15 GB |
| `build` folder | 0.1 GB | 2 GB | 8 GB | 33 GB |
| Tiles: time and memory | 10 s¹, 0.4 GB | 46 s, 4 GB | 21 min, up to 18 GB² | 1 h 45 min, up to 18 GB² |
| Finished tiles | 0.1 GB | 0.65 GB | 5.9 GB | 21 GB |

¹ With time zones, but without compiling the writer and downloading Valhalla's image, which happen once.<br>
² The limit we set. We didn't measure how much of it was needed.

"Lower 48" is a box that takes in southern Canada and northern Mexico, and Germany includes 30 km around it. While
tiles are being built, Valhalla's working files take a few times the space of the finished tiles. On
8 cores the lower 48 took 25 minutes and 1 h 13 min.

To use less memory, run `THREADS=4 docker compose up -d`, and put `setup = ["SET memory_limit = '8GB'"]` at the top of the
config for `build`. [Findings](findings.md#scale) has more.
