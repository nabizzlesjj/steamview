// hls.js's pre-minified full build. Imported by path because the
// bundler does not minify, and the package's default entry is its
// 1.5 MB unminified source. Same API, same types.
declare module "hls.js/dist/hls.min.js" {
  import Hls from "hls.js";
  export default Hls;
}
