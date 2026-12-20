import { cpSync, mkdirSync, rmSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const root = process.cwd();
const publicRoot = join(root, 'public', 'tesseract');
const worker = require.resolve('tesseract.js/dist/worker.min.js');
const coreRoot = dirname(require.resolve('tesseract.js-core'));
const langRoot = dirname(require.resolve('@tesseract.js-data/eng/package.json'));
const coreFiles = [
  'tesseract-core-simd-lstm.wasm.js', 'tesseract-core-simd-lstm.wasm',
  'tesseract-core-lstm.wasm.js', 'tesseract-core-lstm.wasm',
];
rmSync(publicRoot, { recursive: true, force: true });
mkdirSync(join(publicRoot, 'core'), { recursive: true });
mkdirSync(join(publicRoot, 'lang'), { recursive: true });
cpSync(worker, join(publicRoot, 'worker.min.js'));
for (const name of coreFiles) cpSync(join(coreRoot, name), join(publicRoot, 'core', name));
cpSync(join(langRoot, '4.0.0_best_int', 'eng.traineddata.gz'), join(publicRoot, 'lang', 'eng.traineddata.gz'));
console.log('Copied local Tesseract worker, WASM cores, and English model to public/tesseract/.');
