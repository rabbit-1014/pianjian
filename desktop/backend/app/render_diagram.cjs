"use strict";

const { instance } = require('@viz-js/viz');
const sharp = require('sharp');

async function main() {
  let input = "";
  for await (const chunk of process.stdin) input += chunk;
  const request = JSON.parse(input);
  if (!request || typeof request.dot !== "string") throw new Error("invalid input");
  const viz = await instance();
  const svg = viz.renderString(request.dot, { format: "svg" });
  const image = sharp(Buffer.from(svg));
  const metadata = await image.metadata();
  if (!metadata.width || !metadata.height || metadata.width > 1400 || metadata.height > 1200) {
    throw new Error("dimensions rejected");
  }
  const png = await image.png().toBuffer();
  process.stdout.write(JSON.stringify({ width: metadata.width, height: metadata.height, png_hex: png.toString("hex") }));
}

main().catch(() => {
  process.stderr.write("diagram render failed\n");
  process.exitCode = 1;
});
