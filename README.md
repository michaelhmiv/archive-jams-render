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

Optional layers (all default off; plates should be painted WITHOUT these —
the code owns the weather and the light):

- Chase `ignite` / `igniteRate`: bulbs light one by one from `a` at
  igniteRate bulbs/s, with a warm-up flare. `reflect` (uv y waterline) +
  `reflectStrength`: mirrored, vertically stretched, shimmering reflections
  gated by the same ignition. Up to 6 chase segments.
- Glow `t0`: the glow fades in starting at t0 seconds (before that, dark).
- `clouds` / `fog`: `{y0, y1, strength, speed, env:[t0,t1,t2,t3]}` —
  drifting fbm layers over a uv band; env ramps in [t0,t1] and out [t2,t3]
  (t2 > 1e5 = hold forever).
- `windows`: `{rect:[x0,y0,x1,y1], wake:[t0,t1], density}` — window cells
  wink on across the wake window, masked to dark faces of the raw plate.
- `starsRamp`: `[t0, t1]` — stars fade in across the window.
