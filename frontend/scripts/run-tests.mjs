import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootDir = path.resolve(__dirname, "..");
const outDir = fs.mkdtempSync(path.join(os.tmpdir(), "chatbi-frontend-tests-"));

try {
  const tscBin = path.join(rootDir, "node_modules", "typescript", "bin", "tsc");
  const tsconfigPath = path.join(outDir, "tsconfig.test.json");
  fs.writeFileSync(
    tsconfigPath,
    JSON.stringify({
      compilerOptions: {
        module: "commonjs",
        jsx: "react-jsx",
        moduleResolution: "node",
        target: "ES2022",
        esModuleInterop: true,
        skipLibCheck: true,
        strict: true,
        typeRoots: [path.join(rootDir, "node_modules/@types")],
        baseUrl: rootDir,
        paths: {
          "@/*": ["src/*"],
        },
        rootDir: path.join(rootDir, "src"),
        outDir,
      },
      files: [
        path.join(rootDir, "src", "components", "access", "console.tsx"),
        path.join(rootDir, "src", "components", "chat", "domain-gate.tsx"),
        path.join(rootDir, "src", "components", "chat", "chat-workbench.tsx"),
        path.join(rootDir, "src", "components", "shared", "langfuse-span-inspector.tsx"),
        path.join(rootDir, "src", "components", "semantic", "semantic-layer.tsx"),
        path.join(rootDir, "src", "components", "semantic", "embeddings-panel.tsx"),
        path.join(rootDir, "src", "components", "semantic", "sync-feedback-banner.tsx"),
        path.join(rootDir, "src", "lib", "api.ts"),
        path.join(rootDir, "src", "lib", "embedding-sync.ts"),
        path.join(rootDir, "src", "lib", "url-ask.ts"),
        path.join(rootDir, "src", "lib", "navigation.ts"),
      ],
    })
  );

  execFileSync(process.execPath, [tscBin, "-p", tsconfigPath], {
    cwd: rootDir,
    stdio: "inherit",
  });

  fs.writeFileSync(path.join(outDir, "components/access/access.css"), "");
  // Preserve source aliases and resolve project dependencies from the temporary build.
  fs.mkdirSync(path.join(outDir, "node_modules/@"), { recursive: true });
  fs.symlinkSync(path.join(outDir, "app"), path.join(outDir, "node_modules/@/app"), "junction");
  fs.symlinkSync(path.join(outDir, "components"), path.join(outDir, "node_modules/@/components"), "junction");
  fs.symlinkSync(path.join(outDir, "lib"), path.join(outDir, "node_modules/@/lib"), "junction");

  execFileSync(
    process.execPath,
    ["--test", path.join(rootDir, "tests", "roles.test.mjs"), path.join(rootDir, "tests", "navigation.test.mjs"), path.join(rootDir, "tests", "chat.test.mjs"), path.join(rootDir, "tests", "domains.test.mjs"), path.join(rootDir, "tests", "embedding-sync.test.mjs")],
    {
      cwd: rootDir,
      stdio: "inherit",
      env: { ...process.env, NODE_PATH: path.join(rootDir, "node_modules"), TEST_DIST_DIR: path.join(outDir, "lib") },
    }
  );
} finally {
  fs.rmSync(outDir, { recursive: true, force: true });
}
