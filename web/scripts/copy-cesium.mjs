// Cesium's static runtime (web workers, offline NaturalEarthII imagery, widget CSS) is served from /cesium/.
// Air-gapped: nothing is fetched from a CDN or Cesium ion.
import { cpSync, existsSync } from "node:fs";

const src = "node_modules/@cesium/engine/Build";
for (const dir of ["Workers", "ThirdParty", "Assets"]) {
  if (!existsSync(`public/cesium/${dir}`)) cpSync(`${src}/${dir}`, `public/cesium/${dir}`, { recursive: true });
}
