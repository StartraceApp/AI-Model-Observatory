import { build } from "esbuild";
import { cp, readFile, writeFile, mkdir } from "node:fs/promises";
import { pathToFileURL } from "node:url";

export async function bundle(outdir, replayOrigin) {
  await mkdir(outdir, { recursive: true });
  await cp("public", outdir, { recursive: true });
  const manifest = JSON.parse(await readFile("public/manifest.json", "utf8"));
  const site = replayOrigin ?? "https://chatgpt.com";
  const api = replayOrigin ?? "http://127.0.0.1:18765";
  if (replayOrigin) {
    if (new URL(site).hostname !== "127.0.0.1") throw Error("Replay requires loopback");
    manifest.name += " · LOCAL REPLAY";
    manifest.content_scripts[0].matches = ["http://127.0.0.1/*"];
    manifest.host_permissions = ["http://127.0.0.1/*"];
  }
  await writeFile(outdir + "/manifest.json", JSON.stringify(manifest, null, 2));
  await build({
    entryPoints: ["src/content.ts", "src/observer.ts", "src/worker.ts", "src/popup.ts"],
    target: "chrome116",
    bundle: true,
    format: "iife",
    outdir,
    define: {
      AMO_SITE: JSON.stringify(site),
      AMO_API: JSON.stringify(api),
      AMO_SOURCE: JSON.stringify(replayOrigin ? "replay" : "live"),
    },
  });
}
if (import.meta.url === pathToFileURL(process.argv[1]).href) await bundle("dist");
