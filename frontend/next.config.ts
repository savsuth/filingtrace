import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Tailwind CSS 4 runs as a Turbopack loader (written by create-next-app 16.5.1).
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
  // Minimal self-contained server for the Docker image. Standalone output does not
  // include public/ or .next/static; scripts/serve-standalone.mjs and the Dockerfile
  // copy them.
  output: "standalone",
  poweredByHeader: false,
};

export default nextConfig;
