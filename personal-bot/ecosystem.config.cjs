const fs = require("node:fs");
const path = require("node:path");

const venvPosix = path.join(__dirname, ".venv", "bin", "python");
const venvWin = path.join(__dirname, ".venv", "Scripts", "python.exe");
const pythonBin = fs.existsSync(venvPosix)
  ? venvPosix
  : fs.existsSync(venvWin)
    ? venvWin
    : "python3";

module.exports = {
  apps: [
    {
      name: "zalo-personal-ai",
      script: "run.py",
      args: "start",
      interpreter: pythonBin,
      cwd: __dirname,
      autorestart: true,
      restart_delay: 5000,
      max_restarts: 20,
      max_memory_restart: "150M",
      time: true,
      env: {
        PYTHONUNBUFFERED: "1",
        PYTHONUTF8: "1",
      },
    },
  ],
};
