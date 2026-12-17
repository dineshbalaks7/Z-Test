// Format the product source using the existing TypeScript dependency.
import ts from 'typescript';
import fs from 'node:fs';
const files = ['src/pages/Workspace.tsx', 'src/App.tsx', 'src/api/workspace.ts', 'src/config/navigation.ts'];
for (const file of files) {
  let source = fs.readFileSync(file, 'utf8').replace(/^\uFEFF/, '');
  for (const [bad, good] of [['Â·','·'],['â€¦','…'],['â†’','→'],['âœ“','✓'],['â€”','—'],['â€™','’']]) {
    source = source.split(bad).join(good);
  }
  const ast = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, file.endsWith('tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS);
  fs.writeFileSync(file, ts.createPrinter({newLine: ts.NewLineKind.LineFeed}).printFile(ast));
}
