// Drives the browser editor in headless Chrome: upload a file, set an edit, render,
// pull the MP4 out of the page and save it, plus a screenshot of the finished UI.
//   node render_test.mjs <base-url> <video> <music> <out.mp4> <screenshot.png>
import puppeteer from 'puppeteer-core';
import fs from 'node:fs';

const [, , base, videoPath, musicPath, outPath, shotPath] = process.argv;

const browser = await puppeteer.launch({
  executablePath: '/usr/bin/google-chrome',
  headless: 'new',
  args: ['--no-sandbox', '--disable-dev-shm-usage', '--autoplay-policy=no-user-gesture-required',
         '--window-size=1400,1000'],
});
const page = await browser.newPage();
await page.setViewport({ width: 1400, height: 1000 });
page.on('console', (msg) => {
  const t = msg.text();
  if (!t.includes('favicon')) console.log('  [page]', t.slice(0, 200));
});
page.on('pageerror', (err) => console.log('  [page error]', err.message));

console.log('opening', base + '/editor');
await page.goto(base + '/editor', { waitUntil: 'networkidle2' });

const input = await page.$('#files');
await input.uploadFile(videoPath);
await page.waitForFunction(() => document.getElementById('clips').children.length > 0, { timeout: 30000 });

const musicInput = await page.$('#music');
await musicInput.uploadFile(musicPath);

await page.evaluate(() => {
  document.getElementById('trimStart').value = '0';
  document.getElementById('trimEnd').value = '6';
  document.getElementById('aspect').value = '9:16';
  document.getElementById('fps').value = '30';
  document.getElementById('captions').value =
    '0.4-2.6 Captions burned in the browser\n3.0-5.6 With WebCodecs, no server';
  document.getElementById('text').value = 'BROWSER RENDER';
  document.getElementById('textStart').value = '1';
  document.getElementById('textEnd').value = '5';
  document.getElementById('textAnim').value = 'pop';
  document.getElementById('musicLevel').value = '0.25';
  document.getElementById('fadeOut').value = '1';
});

const started = Date.now();
await page.click('#render');
await page.waitForFunction(
  () => document.getElementById('result').style.display === 'block' ||
        document.getElementById('status').className === 'err',
  { timeout: 240000, polling: 500 },
);
const status = await page.$eval('#status', (el) => el.textContent);
console.log('  status:', status);
if ((await page.$eval('#status', (el) => el.className)) === 'err') {
  await browser.close();
  process.exit(1);
}

const b64 = await page.evaluate(async () => {
  const link = document.getElementById('download');
  const buf = new Uint8Array(await (await fetch(link.href)).arrayBuffer());
  let binary = '';
  const CHUNK = 0x8000;
  for (let i = 0; i < buf.length; i += CHUNK) {
    binary += String.fromCharCode.apply(null, buf.subarray(i, i + CHUNK));
  }
  return btoa(binary);
});
fs.writeFileSync(outPath, Buffer.from(b64, 'base64'));
await page.screenshot({ path: shotPath, fullPage: false });
console.log(`  rendered in ${((Date.now() - started) / 1000).toFixed(1)}s -> ${outPath} (${(fs.statSync(outPath).size / 1e6).toFixed(2)} MB)`);
await browser.close();
