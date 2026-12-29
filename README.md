# archive-jams-render

Sharded WebGL frame renderer for **Archive Jams** living-slideshow reels
(Muse-generated still plates + code spot-animation, composited with a cassette
overlay downstream).

Frames are independent functions of their timestamp, so a render splits
cleanly across parallel GitHub Actions jobs (public repo = free minutes).
Plates are never committed: each run downloads them from expiring links
passed as workflow inputs, and finished frames return as run artifacts.

## Dispatch

```
gh workflow run render.yml \
  -f plates="https://…/plateA.png,https://…/plateB.png,https://…/plateD.png" \
  -f config="$(cat config.json)" \
  -f shards=6
gh run watch
gh run download   # frames-<shard>/ artifact dirs
```

## Config

```json
{
  "fps": 30, "totalFrames": 900, "width": 1080, "height": 1920,
  "plates": 3,
  "fades": [{ "center": 10, "width": 5 }, { "center": 20, "width": 5 }],
  "chases": [{ "a": [0.529, 0.905], "b": [0.514, 0.575], "n": 26, "phase": 0 }],
  "glows": [{ "x": 0.42, "y": 0.375, "r": 0.077, "strength": 0.055, "speed": 1.3, "phase": 0, "squash": 1.6 }],
  "twinkle": 1, "flare": 1, "neonHum": 1, "snow": 1, "stars": 1,
  "shootingStars": true, "streetShimmer": true
}
```

Coordinates are uv (x: 0..1 across frame width, y: 0..1 from bottom).
`fades[i]` is the transition into plate `i+1`. Chase segments and glow points
come from the per-show spot evaluation (see the Archive Jams plate pipeline).
