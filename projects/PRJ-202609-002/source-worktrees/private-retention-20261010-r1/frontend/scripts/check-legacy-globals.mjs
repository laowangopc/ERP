// Fails when a classic browser script (web/*.js) references a name that no
// script defines. The scripts share one global scope, so every top-level
// declaration and window.X assignment across all of them counts as defined.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import * as acorn from 'acorn';
import { Linter } from 'eslint';
import globals from 'globals';

const web = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../web');
const files = fs.readdirSync(web).filter((name) => name.endsWith('.js')).sort();
const shared = new Set();
for (const file of files) {
  const source = fs.readFileSync(path.join(web, file), 'utf8');
  const tree = acorn.parse(source, { ecmaVersion: 'latest', sourceType: 'script' });
  for (const node of tree.body) {
    if (node.type === 'FunctionDeclaration' || node.type === 'ClassDeclaration') shared.add(node.id.name);
    if (node.type === 'VariableDeclaration') for (const d of node.declarations) if (d.id.type === 'Identifier') shared.add(d.id.name);
  }
  for (const match of source.matchAll(/window\.([A-Za-z_$][\w$]*)\s*=/g)) shared.add(match[1]);
}
const scope = { ...globals.browser };
for (const name of shared) scope[name] = 'readonly';
const linter = new Linter();
let problems = 0;
for (const file of files) {
  const messages = linter.verify(fs.readFileSync(path.join(web, file), 'utf8'), {
    languageOptions: { ecmaVersion: 'latest', sourceType: 'script', globals: scope },
    rules: { 'no-undef': 'error' },
  });
  for (const message of messages) {
    problems += 1;
    console.error(`web/${file}:${message.line}:${message.column} ${message.message}`);
  }
}
console.log(`legacy scripts: ${files.length}, undefined references: ${problems}`);
process.exit(problems ? 1 : 0);
