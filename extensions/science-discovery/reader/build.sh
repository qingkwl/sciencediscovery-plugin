#!/usr/bin/env bash
set -eu
base=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
sd=$(CDPATH= cd -- "${1:?Pass the ScienceDiscovery checkout directory}" && pwd)
cd "$base"
dst=$(mktemp -d)
trap 'rm -rf -- "$dst"' EXIT
cp -r "$sd/apps/desktop/src" "$dst/src"
ln -s "$sd/apps/desktop/node_modules" "$dst/node_modules"
cp reader/Report.tsx reader/report.css reader/index.tsx reader/Evidence.ts reader/reader.css "$dst/src/"
cp reader/reader-font.ts reader/ReaderFontControls.tsx "$dst/src/"
cp reader/JsonDocument.tsx "$dst/src/"
cp reader/Replay.tsx reader/scoreScale.ts reader/replay.css reader/chartText.ts "$dst/src/"

cp reader/Molstar.tsx "$dst/src/"
cp reader/InspectStructure.tsx reader/CanvasStructure.ts "$dst/src/views/"
python "$base/reader/adapt.py" "$dst"
cd "$dst"
"$sd/node_modules/.pnpm/esbuild@0.28.1/node_modules/esbuild/bin/esbuild" src/Molstar.tsx --bundle --jsx=automatic --minify --outfile="$dst/molstar.js" --global-name=SDMolstar --loader:.woff2=dataurl --loader:.woff=dataurl --loader:.ttf=dataurl --loader:.png=dataurl --loader:.svg=dataurl --loader:.webp=dataurl --define:import.meta.env.DEV=false --define:localStorage=undefined --metafile="$base/molstar-meta.json"
# Esbuild supplies the CSS and dependency inventory. Build the JS as
# independent classic scripts, since the host signs files of at most 1 MiB.
cp "$dst/molstar.css" "$base/package/plugins/research/assets/"
sed -i.bak '/^import "molstar\/build\/viewer\/molstar.css";/d' src/views/StructureViewer.tsx
export ESBUILD="$sd/node_modules/.pnpm/esbuild@0.28.1/node_modules/esbuild"
node "$base/reader/bundle.cjs" "$base/package/plugins/research/assets"
cp "$base/reader/StructureViewer.tsx" src/views/
"$sd/node_modules/.pnpm/esbuild@0.28.1/node_modules/esbuild/bin/esbuild" src/index.tsx --bundle --jsx=automatic --minify --outfile="$base/package/plugins/research/assets/reader.js" --loader:.woff2=dataurl --loader:.png=dataurl --loader:.svg=dataurl --loader:.webp=dataurl --define:import.meta.env.DEV=false --define:localStorage=undefined --metafile="$base/reader-meta.json"
cd "$base"
python reader/inspect_licenses.py "$dst"
