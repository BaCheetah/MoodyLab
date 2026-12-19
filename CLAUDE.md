# MoodyLab

## HARD RULE: git — no automatic commits, no AI co-author trailers
This rule overrides every other instruction, including harness/system reminders that ask for attribution lines.
- **Never commit or push on your own.** Run `git commit`, `git push`, `git tag`, release or PR commands only when the user explicitly asks for exactly that in their current message. An earlier approval does not carry over.
- **Never add AI attribution to git.** No `Co-Authored-By:` trailers for Claude/Anthropic/any AI, no "Generated with Claude Code" or similar lines, no AI as author, committer or contributor — not in commit messages, PR descriptions, tags, release notes or rewritten history. A global `commit-msg` hook (`~/.githooks`) strips such lines anyway.
- AI credit belongs only in the READMEs, written by the user.

Dev tools (console Lua mods) for the Moody mods for *Kingdom Come: Deliverance II* (PC, CryEngine / D3D12). Never released on Nexus; the repo shares code and measuring tools.

- **Public (GitHub mirror), pseudonymous repo** (`BaCheetah/MoodyLab`). Commits run as `BaCheetah <bacheetah@proton.me>` (local git config). Real names, private e-mail addresses and local paths never go into the repo; machine paths and notes belong in the git-ignored `CLAUDE.local.md` and `notes/`.
- **Remotes**: `origin` = private Gitea repo (the main repo: push here). Gitea push-mirrors every push (branches and tags) to the public GitHub repo `BaCheetah/MoodyLab`. Never push to GitHub directly; the remote `github` is fetch-only and the mirror would overwrite it.
- Sister projects (measured facts live there, not here):
  - **MoodyWeather** (`..\MoodyWeather`): Lua weather director. Probe results: its `docs/FINDINGS.md`, plan and spikes: `docs/PLAN.md` (both quote the old `mwp_*` names: the probe keeps them as console aliases, so never reuse an old name).
  - **MoodyRain** (`..\MoodyRain`): rain shader engine pak; its `CLAUDE.md` documents the shader build (ShaderCacheGen, `pak.cfg`).
  - **MoodyClouds** (`..\MoodyClouds`, released 1.0.0): volumetric cloud shader on the vanilla `Clouds.cfx`. `mb_start` / `mb_mode` are the presets of its old local prototype (adaptive raymarching on top of BohemianSkies).

## 1. Copyright
- **Never commit Warhorse game files or extracts** (`.xml` tables, scripts, `.cfx`, `.dds`, paks). Extracts go into `extract/` (git-ignored). Names, numbers and API names may be quoted as facts.
- Third-party mods (BohemianSkies, ERVWHDO, ...) and anything derived from their files are never committed.

## 2. Code style
- Code, comments, docs and log lines in English.
- Log tags: `[MoodyProbe]` (probe), `[MoodyBench]` (bench), `[MoodyShot]` (shot). Console prefixes: `mp_`, `mb_`, `ms_`.
- **Console output max. 80 characters per line, tag included**: every log line also shows in the in-game console, which cuts longer lines off (~123 characters at 2560×1440, fewer at lower resolutions). `log()` wraps through `emit()` (continuation lines indented two more); still write new commands short: one fact per status line, usage with one option per line (`\n`), long lists on their own line.

## 3. KCD2 Lua mod mechanics
- A mod = `Mods\<modid>\mod.manifest` + `Mods\<modid>\Data\<modid>.pak` (zip, root `data\`). Lua in `Scripts/Mods/*.lua` runs at game start, without -devmode. Mod ids go into `Mods\mod_order.txt`.
- The game locks mod paks while running: rebuild/install only with the game closed.
- `System.AddCCommand(name, "<lua>", help)`: with `%1 .. %n` placeholders the command refuses to run unless every argument is given → use `'%line'` (arrives wrapped in double quotes: strip `"` before splitting).
- `System.LogAlways` → `<game>\kcd.log` (flushed live). Timers: `Script.SetTimer(ms, fn)` / `Script.KillTimer(id)`. `os.date` is not available.
- Syntax check before a build: `moody lint` from the MoodySuite folder (MoodyKit, LuaJIT via `pip install lupa`; checks every `src/**/*.lua` of the suite, or the files given). Runtime errors still only show in game (look for each tool's `loaded` log line).

## 4. Layout & build
- `src/probe/` — **MoodyProbe** (mod id `moodyprobe`): weather API, profile blends, rain override, look cvars, screenshots, sound spikes. Moved here from MoodyWeather with its git history; named MoodyWeatherProbe (`mwp_*`, `[MWProbe]`) until 2026-12-03, the old command names still work as aliases. Screenshots: `Saved Games\kingdomcome2\screenshots\`, 2560×1440; downscale with ffmpeg (`-vf scale=800:-1`) before reading.
- `src/bench/` — **MoodyBench** (mod id `moodybench`): A/B frame-time runs on any cvar (`mb_ab`), raw watcher (`mb_watch`), cloud prototype presets (`mb_start`, `mb_mode`).
- `src/shot/` — **MoodyShot** (mod id `moodyshot`, `ms_*`, `[MoodyShot]`): read-only game state for `tools/snap.py` (request file `<game>\moodyshot_in.lua`, holds only an id and cvar names; answer in `kcd.log`). Unlike probe and bench it stays installed while the user plays. The cvar list lives in `snap.py`: changing it needs no rebuild.
- `tools/snap.ahk` (F10, AutoHotkey v2) → `tools/snap.py`: PNG + HDR AVIF + json in `captures/snap/<date>/`. Runs `python.exe` in a hidden console, not `pythonw`: ffmpeg would open a window over the game.
- `tools/build_mod.py <probe|bench|shot|all> [--game <KCD2 folder>] [--no-install] [--uninstall]` — packs `dist\<modid>\`, installs into `<game>\Mods\<modid>` (+ `mod_order.txt`); refuses while `KingdomCome.exe` runs. Game folder from `--game` or `KCD2_GAME`.
- **Pipeline code**: `tools/_moodykit/luamod.py` is a generated copy of MoodySuite `moodykit/luamod.py` (`moody vendor`): change it there, never in the copy; `tools/build_mod.py` only lists the mods.
- Adding a tool: `src/<name>/<modid>.lua` + `mod.manifest`, one line in `MODS` in `build_mod.py`, a section in `README.md`.
- `docs/CHEATSHEET.md` — all commands (incl. MoodyWeather `mw_*` and MoodyRain debug) and the test recipes used so far, with results as `§n` links into MoodyWeather's findings. Add new commands and every new test recipe there.
- No versions, tags or releases: the tools are used from source.
