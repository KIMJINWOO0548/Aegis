import {mkdir, readFile, writeFile} from 'node:fs/promises';
import {fileURLToPath} from 'node:url';
import react from '@vitejs/plugin-react';
import {build} from 'vite';

const demoRoot = fileURLToPath(new URL('.', import.meta.url));
const outputDirectory = new URL('../../docs/demo/', import.meta.url);
const outputFile = new URL('aegis-insight-demo.html', outputDirectory);
const licenseFiles = [
  ['Stageshow', 'stageshow/LICENSE'],
  ['React', '../node_modules/react/LICENSE'],
  ['React DOM', '../node_modules/react-dom/LICENSE'],
  ['Lucide', '../node_modules/lucide-react/LICENSE'],
  ['JetBrains Mono', '../public/fonts/JetBrainsMono-OFL.txt'],
];

const result = await build({
  configFile: false,
  root: demoRoot,
  base: './',
  publicDir: false,
  plugins: [react()],
  resolve: {alias: {'@': fileURLToPath(new URL('../src/', import.meta.url))}},
  esbuild: {legalComments: 'eof'},
  build: {
    write: false,
    modulePreload: false,
    cssCodeSplit: false,
    assetsInlineLimit: () => true,
    rollupOptions: {output: {inlineDynamicImports: true}},
  },
});

const files = result.output;
if (!Array.isArray(files)) throw new Error('Expected one Vite bundle for the offline demo.');

const entry = files.find(file => file.type === 'chunk' && file.isEntry);
const page = files.find(file => file.type === 'asset' && file.fileName === 'index.html');
const stylesheet = files.find(file => file.type === 'asset' && file.fileName.endsWith('.css'));
if (!entry || !page || !stylesheet || files.length !== 3 || entry.imports.length || entry.dynamicImports.length) {
  throw new Error(`Expected bundled HTML, JavaScript, and CSS only. Received ${files.map(file => file.fileName).join(', ')}.`);
}

const assetText = asset => Buffer.from(asset.source).toString('utf8');
const html = assetText(page);
const css = assetText(stylesheet);
const scriptTag = `<script type="module" crossorigin src="./${entry.fileName}"></script>`;
const stylesheetTag = `<link rel="stylesheet" crossorigin href="./${stylesheet.fileName}">`;
if (!html.includes(scriptTag) || !html.includes(stylesheetTag)) {
  throw new Error('Unexpected Vite HTML asset references. The offline demo was not written.');
}

// The browser-targeted esbuild minifier escapes inline closing tags. Reject
// output that could escape the HTML raw-text elements before writing it.
if (/<\/script\b|<!--[\s\S]*<script\b/i.test(entry.code) || /<\/style\b/i.test(css)) {
  throw new Error('Vite emitted content that cannot safely be embedded in an HTML script or style tag.');
}

const notices = await Promise.all(licenseFiles.map(async ([name, path]) => {
  const license = await readFile(new URL(path, import.meta.url), 'utf8');
  return `${name}\n${license.trim()}`;
}));
const licenseText = notices.join('\n\n');
if (licenseText.includes('-->')) throw new Error('A bundled license cannot be included as an HTML comment.');

const standalone = html
  .replace('</head>', () => `<!-- Bundled licenses\n\n${licenseText}\n-->\n</head>`)
  .replace(stylesheetTag, () => `<style>\n${css.trimEnd()}\n</style>`)
  .replace(scriptTag, () => `<script type="module">\n${entry.code.trimEnd()}\n</script>`);

await mkdir(outputDirectory, {recursive: true});
await writeFile(outputFile, standalone, 'utf8');
process.stdout.write(`Built ${fileURLToPath(outputFile)} (${Buffer.byteLength(standalone).toLocaleString('en-US')} bytes).\n`);
