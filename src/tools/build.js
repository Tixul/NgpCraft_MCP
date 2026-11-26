// ngpc_build — create or build a Neo Geo Pocket (Color) project with the NgpCraft toolchain
// (C compiler, assembler and linker written in Python; no Toshiba program needed).
// Runs the vendored `ngpcraft` command line: vendor/ngpcraft_toolchain/ngpcraft.py
// (synchronised from the NgpCraft_Toolchain repository by scripts/sync_vendor_toolchain.sh).
import { spawn } from "node:child_process";
import { stat } from "node:fs/promises";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const NGPCRAFT = join(__dirname, "..", "..", "vendor", "ngpcraft_toolchain", "ngpcraft.py");

function runNgpcraft(args, { timeoutMs }) {
  return new Promise((res) => {
    const py = process.platform === "win32" ? "python" : "python3";
    const child = spawn(py, [NGPCRAFT, ...args], {
      windowsHide: true,
      env: { ...process.env, PYTHONIOENCODING: "utf-8" },
    });
    let out = "";
    let err = "";
    let timedOut = false;
    const to = setTimeout(() => {
      timedOut = true;
      child.kill("SIGTERM");
    }, timeoutMs);
    child.stdout.on("data", (d) => (out += d.toString()));
    child.stderr.on("data", (d) => (err += d.toString()));
    child.on("error", (e) => res({ exit: -1, out, err: `${err}\nspawn error: ${e.message}`, timedOut }));
    child.on("close", (exit) => {
      clearTimeout(to);
      res({ exit, out, err, timedOut });
    });
  });
}

export const definition = {
  name: "ngpc_build",
  description:
    "Create or build a Neo Geo Pocket (Color) ROM with the NgpCraft toolchain (open-source C compiler, assembler and linker for the Toshiba TLCS-900/H; no Toshiba program needed). " +
    "action='new': creates a minimal project (a 'Hello' screen; the whole program is src/main.c with the cartridge header, interrupt vectors, watchdog and BIOS font). " +
    "action='build': builds a project folder: its makefile (or makefile_win / makefile_linux) gives the objects and -D defines; without a makefile every .c/.asm of src/ is compiled. " +
    "Projects written for the vendor toolchain (old templates included) build unchanged. debug=true also writes <ROM>.ngdbg (C lines + all function names) for the NgpCraft Emulator's Source tab; the ROM is byte-identical with or without it. " +
    "⚠️ ALPHA: the assembler and linker are mature (commercial ROMs round-trip byte-identical); the C COMPILER IS EXPERIMENTAL and can still generate wrong code without warning on unusual expressions. For a ROM that must ship, cross-check with ngpc_compile_official when the Toshiba toolchain is available.",
  inputSchema: {
    type: "object",
    properties: {
      action: {
        type: "string",
        enum: ["new", "build"],
        description: "'new' creates a project folder, 'build' builds one.",
      },
      project_dir: {
        type: "string",
        description: "Absolute path of the project folder (for 'new': must not exist or be empty).",
      },
      output: {
        type: "string",
        description: "build: ROM path. Default: <project>/bin/<NAME>.ngc (NAME from the makefile, else 'main').",
      },
      size: {
        type: "string",
        description: "build: pad the ROM to a fixed size, e.g. '2M' (flash carts). Default: next power of two, 128 KB minimum.",
      },
      debug: {
        type: "boolean",
        default: false,
        description: "build: also write <ROM>.ngdbg for source-level debugging in the NgpCraft Emulator.",
      },
      jobs: {
        type: "integer",
        description: "build: number of parallel compile processes (default: up to 4).",
      },
      overrides: {
        type: "array",
        items: { type: "string" },
        description: "build: makefile variable overrides 'VAR=value', e.g. 'SYSTEM_LIB=C:/path/system.lib'.",
      },
      timeout_s: {
        type: "integer",
        default: 900,
        description: "Timeout in seconds (the first build of a large project can take minutes; later builds use a cache).",
      },
    },
    required: ["action", "project_dir"],
  },
};

export async function handler({ action, project_dir, output, size, debug = false, jobs, overrides = [], timeout_s = 900 }) {
  try {
    await stat(NGPCRAFT);
  } catch {
    return {
      ok: false,
      message: "vendor/ngpcraft_toolchain is missing: run scripts/sync_vendor_toolchain.sh <NgpCraft_Toolchain checkout>",
    };
  }
  const dir = resolve(project_dir);
  const args = [action, dir];
  if (action === "build") {
    if (output) args.push("-o", resolve(output));
    if (size) args.push("--size", String(size));
    if (debug) args.push("-g");
    if (jobs) args.push("-j", String(jobs));
    for (const o of overrides) args.push(String(o));
  } else if (action !== "new") {
    return { ok: false, message: `Unknown action '${action}' (use 'new' or 'build')` };
  }
  const r = await runNgpcraft(args, { timeoutMs: Math.max(30, timeout_s) * 1000 });
  const log = (r.out + (r.err ? `\n${r.err}` : "")).trim();
  if (r.exit !== 0 || r.timedOut) {
    return {
      ok: false,
      action,
      exit: r.exit,
      timed_out: r.timedOut,
      log: log.slice(-6000),
    };
  }
  if (action === "new") {
    return {
      ok: true,
      action,
      project_dir: dir,
      next_steps: [
        "Edit src/main.c (or add .c/.asm files anywhere under src/)",
        "Build: ngpc_build with action='build' and the same project_dir",
      ],
      log,
    };
  }
  const m = log.match(/\[ngpcraft\] (.+\.ngc|.+\.ngp|\S+) \((\d+) KB, title '([^']*)'\)/);
  const d = log.match(/\[ngpcraft\] (.+\.ngdbg)/);
  return {
    ok: true,
    action,
    rom: m ? m[1] : null,
    size_kb: m ? Number(m[2]) : null,
    title: m ? m[3] : null,
    ngdbg: d ? d[1] : null,
    log: log.slice(-4000),
  };
}
