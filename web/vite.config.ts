import { resolve } from "node:path";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { build } from "esbuild";

export default defineConfig({
  // Keep hashed lazy imports reachable for desktop windows opened before a local rebuild.
  build: { emptyOutDir: process.env.VITE_KEEP_ASSETS !== "1" },
  plugins: [react(), {
    name: "sandbox-markup",
    resolveId(id) {
      if (id === "virtual:markup" || id === "virtual:office") return "\0"+id;
    },
    async load(id) {
      if (id !== "\0virtual:markup" && id !== "\0virtual:office") return;
      const bundle = await build({
        entryPoints:[id.endsWith("office") ? "src/nim/officeFrame.ts" : "src/nim/mockup/frame.ts"], define:{"process.env.NODE_ENV": JSON.stringify("production")}, bundle:true, write:false,
        format:"iife", minify:true, metafile:true,
      });
      for (const file of Object.keys(bundle.metafile.inputs)) this.addWatchFile(resolve(file));
      return "export default " + JSON.stringify(bundle.outputFiles[0].text);
    },
  }],
  test: {
    environment: "jsdom",
    setupFiles: "./tests/setup.ts",
  },
});
