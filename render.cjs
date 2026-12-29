// Shard renderer: renders frames [start, end) of a living-slideshow config.
// Usage: node render.cjs --config config.json --plates plate1.png,plate2.png,... --start 0 --end 150 --out frames
const { chromium } = require('playwright');
const fs = require('fs'); const path = require('path');

function arg(name, def){
  const i = process.argv.indexOf('--' + name);
  return i >= 0 ? process.argv[i + 1] : def;
}
(async () => {
  const cfg = JSON.parse(fs.readFileSync(arg('config', 'config.json'), 'utf8'));
  const plateFiles = arg('plates', '').split(',').filter(Boolean);
  const start = parseInt(arg('start', '0'), 10);
  const end = parseInt(arg('end', String(cfg.totalFrames)), 10);
  const outDir = arg('out', 'frames');
  const W = cfg.width || 1080, H = cfg.height || 1920, FPS = cfg.fps || 30;
  fs.mkdirSync(outDir, { recursive: true });
  const dataUrl = f => 'data:image/png;base64,' + fs.readFileSync(f).toString('base64');
  const browser = await chromium.launch({ args: ['--enable-unsafe-swiftshader', '--use-angle=swiftshader', '--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: W, height: H } });
  page.on('pageerror', e => console.error('PAGE ERROR', e.message));
  await page.goto('file://' + path.join(__dirname, 'renderer.html'));
  await page.evaluate(([w, h]) => window.setup(w, h), [W, H]);
  await page.evaluate(c => window.setConfig(c), cfg);
  await page.evaluate(urls => window.setPlates(urls), plateFiles.map(dataUrl));
  console.log('plates loaded:', plateFiles.length, 'rendering', start, 'to', end);
  for (let n = start; n < end; n++) {
    const t = n / FPS;
    const url = await page.evaluate((tt) => window.renderFrame(tt), t);
    fs.writeFileSync(path.join(outDir, `f${String(n).padStart(4, '0')}.png`), Buffer.from(url.split(',')[1], 'base64'));
    if (n % 30 === 0) console.log('frame', n);
  }
  await browser.close();
  console.log('SHARD DONE', start, end);
})().catch(e => { console.error('FAIL', e); process.exit(1); });
