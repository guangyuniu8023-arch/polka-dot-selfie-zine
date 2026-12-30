# polka-dot-selfie-zine (波点自拍海报集)

In-app Agent skill: 9-page fashion-zine horizontal slide reel (`736×984`, 30fps, default 18.0s H.264 MP4, configurable `duration`/`speed`) mixing full-bleed & letterboxed photo spreads, deep-navy polka dots, glossy sky-blue pearls, vertically stretched neon-pink display typography, a geometric sky-blue `ok` graphic badge, monospace editorial typography, and a punchy condensed closing cover title.

- **Effect ID**: `b5-f051`
- **Output**: MP4 `736×984` · 30fps · 540 frames (`18.0s`, 9 pages × 60 frames, last 12 frames quintic slide) · H.264 `yuv420p`
- **Multi-Photo Friendly**: Gracefully accepts `1..N` photos (auto-cycling with varied crop focuses).
- **In-App Compliant**: 100% offline deterministic rendering (Python stdlib + Pillow + NumPy + ffmpeg), bundled OFL fonts, zero external APIs or runtime downloads, zero synthesized BGM.

## Quick Usage

See [SKILL.md](SKILL.md) for the full in-app execution contract and [references/params.md](references/params.md) for all JSON parameters.

```bash
python3 scripts/render.py --out work_zine --config-json '{"photos":["p1.jpg","p2.jpg"],"text":["HEY.","FRAME 04","SOFT","QUIET DUSK","CITY WINDOW","PINK LATTE","AFTER HOURS"]}'
```

## License

MIT (see [LICENSE](LICENSE); bundled fonts licensed under SIL OFL 1.1 in `assets/fonts/OFL.txt`).
