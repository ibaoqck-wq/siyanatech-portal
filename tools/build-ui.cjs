const { readFileSync, writeFileSync, copyFileSync, existsSync } = require('node:fs');
const { join } = require('node:path');

const target = join('assets', 'ui');
const fonts = join('node_modules', '@fontsource-variable', 'cairo');
const icons = join('node_modules', '@fortawesome', 'fontawesome-free');
const iconCss = readFileSync(join(icons, 'css', 'fontawesome.css'), 'utf8');
const iconCodes = new Map([...iconCss.matchAll(/\.(fa-[\w-]+)\s*\{\s*--fa:\s*"([^"]+)";/g)]
  .map(([, name, code]) => [name, code]));
const source = ['index.html', 'offline.html', 'portal.js']
  .filter((name) => existsSync(name))
  .map((name) => readFileSync(name, 'utf8')).join('\n');

for (const language of ['arabic', 'latin-ext', 'latin']) {
  const name = `cairo-${language}-wght-normal.woff2`;
  copyFileSync(join(fonts, 'files', name), join(target, name));
}
const cairoCss = readFileSync(join(fonts, 'index.css'), 'utf8')
  .replaceAll('Cairo Variable', 'Cairo')
  .replaceAll('./files/', './');
writeFileSync(join(target, 'fonts.css'), cairoCss);
copyFileSync(join(fonts, 'LICENSE'), join(target, 'cairo-LICENSE'));
copyFileSync(join(icons, 'webfonts', 'fa-solid-900.woff2'), join(target, 'fa-solid-900.woff2'));
copyFileSync(join(icons, 'LICENSE.txt'), join(target, 'fontawesome-LICENSE.txt'));
copyFileSync(join('node_modules', 'tailwindcss', 'LICENSE'), join(target, 'tailwind-LICENSE'));

const css = new Set();
for (const [name] of source.matchAll(/\bfa-[a-z][\w-]*\b/g)) {
  if (name === 'fa-solid') continue;
  const code = iconCodes.get(name);
  if (!code) throw new Error(`Unknown icon ${name}`);
  css.add(`.${name}::before{content:"${code}"}`);
}
const iconFont = '@font-face{font-family:"Portal Icons";src:url("/assets/ui/fa-solid-900.woff2") format("woff2");font-style:normal;font-weight:900;font-display:block}.fa-solid{display:inline-block;font-family:"Portal Icons";font-weight:900;font-style:normal;line-height:1;text-rendering:auto}';
writeFileSync(join(target, 'icons.css'), [iconFont, ...[...css].sort()].join('\n') + '\n');
