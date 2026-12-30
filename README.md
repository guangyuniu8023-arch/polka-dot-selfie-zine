# polka-dot-selfie-zine (波点自拍海报集)

In-app Agent skill: high-fashion zine horizontal slide reel (`736×984`, 30fps, 2.0s/page with 12-frame quintic horizontal page turns, H.264 MP4) cycling cleanly across the 6 signature `f051` editorial archetypes: full-bleed glossy cyan pearl bead streams, letterboxed airy monospace matrix with thin white accent rule, letterboxed 2.35× tall hot-pink condensed display word, letterboxed 4× supersampled geometric sky-blue `ok`, letterboxed left-white/right-photo deep-navy polka-dot split panel, and full-bleed royal-blue stacked editorial cover finale.

- **Effect ID**: `b5-f051`
- **Output**: MP4 `736×984` · 30fps · 60 frames/page (2.0s/page, configurable `duration`/`speed`) · H.264 `yuv420p`
- **1..N Mixed Media**: Accepts any arbitrary count (`1..N`) of photos AND/OR video clips mixed freely; video pages play live motion inside each zine spread.
- **In-App Compliant**: 100% offline deterministic rendering (Python stdlib + Pillow + NumPy + optional guarded OpenCV + ffmpeg), bundled OFL fonts, zero external APIs or runtime downloads, clean silent default.

## Quick Usage

See [SKILL.md](SKILL.md) for the full in-app execution contract and [references/params.md](references/params.md) for all JSON parameters.

```bash
python3 scripts/render.py --out work_zine --config-json '{"photos":["p1.jpg","clip1.mp4","drink.jpg","dog.jpg","city.jpg","snow.png"],"text":["NIGHT FRAME SOFT GLOW","SWEET.","window view / quiet street","WINTER\nSNOW\nSIGN","december frame 06"]}'
```

## License

MIT (see [LICENSE](LICENSE); bundled fonts licensed under SIL OFL 1.1 in `assets/fonts/OFL.txt`).
