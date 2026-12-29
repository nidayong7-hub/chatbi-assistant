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
        moduleResolution: "node",
        target: "ES2022",
        esModuleInterop: true,
        skipLibCheck: true,
        strict: true,
        baseUrl: rootDir,
        paths: {
          "@/*": ["src/*"],
        },
        rootDir: path.join(rootDir, "src"),
        outDir,
      },
      files: [
        path.join(rootDir, "src", "lib", "authz.ts"),
        path.join(rootDir, "src", "lib", "navigation.ts"),
      ],
    })
  );

  execFileSync(process.execPath, [tscBin, "-p", tsconfigPath], {
    cwd: rootDir,
    stdio: "inherit",
  });

  execFileSync(
    process.execPath,
    ["--test", path.join(rootDir, "tests", "navigation.test.mjs")],
    {
      cwd: rootDir,
      stdio: "inherit",
      env: { ...process.env, TEST_DIST_DIR: path.join(outDir, "lib") },
    }
  );
} finally {
  fs.rmSync(outDir, { recursive: true, force: true });
}
