// Starts the API with the free Google Gemini key (GEMINI_API_KEY in .env) instead of the paid
// provider. Nothing is written to .env and the key is never printed.
import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";

const line = readFileSync(".env", "utf8")
  .split(/\r?\n/)
  .find((l) => l.startsWith("GEMINI_API_KEY="));
const key = line?.slice("GEMINI_API_KEY=".length).trim().replace(/^["']|["']$/g, "");
if (!key) {
  console.error("GEMINI_API_KEY is missing in .env");
  process.exit(1);
}
const env = {
  ...process.env,
  AI_PROVIDER: "openrouter",
  OPENROUTER_BASE_URL: "https://generativelanguage.googleapis.com/v1beta/openai",
  OPENROUTER_API_KEY: key,
  OPENROUTER_MODEL: process.env.FREE_AI_MODEL ?? "gemini-3.5-flash-lite",
  AI_PICTURE_READS: "1", // the free quota is small
};
const args = ["scripts/uv.mjs", "run", "--directory", "apps/api", "uvicorn", "app.main:app"];
const child = spawn(process.execPath, [...args, "--port", "8000"], { stdio: "inherit", env });
child.on("exit", (code) => process.exit(code ?? 1));
for (const signal of ["SIGINT", "SIGTERM"]) process.on(signal, () => child.kill(signal));
