# MoodyLab

Dev tools for the Moody mods for *Kingdom Come: Deliverance II* ([MoodyWeather](https://github.com/BaCheetah/MoodyWeather), [MoodyRain](https://github.com/BaCheetah/MoodyRain)). These are console tools for measuring and testing the game. Players do not need them, and they are not released on Nexus.

Both tools are plain Lua mods for the `Mods` folder. They run without `-devmode` and write everything to `kcd.log` in the game folder.

**Cheat sheet:** [docs/CHEATSHEET.md](docs/CHEATSHEET.md) lists every command (director, probe, bench, MoodyRain debug) and the test recipes used so far.

## Tools

### MoodyWeatherProbe (`src/probe`, mod id `moodyweatherprobe`, tag `[MWProbe]`)
A probe for the game's weather and look systems. The measured results are in MoodyWeather's [docs/findings-phase0.md](https://github.com/BaCheetah/MoodyWeather/blob/main/docs/findings-phase0.md).

| Command | What it does |
|---|---|
| `mwp_dump` | List the `EnvironmentModule` / `Calendar` functions and the weather cvars |
| `mwp_set <profile> [blend=0] [force=1] [rebuild=1]` | Call `EnvironmentModule.BlendTimeOfDay` directly |
| `mwp_watch [sec]` | Log game time, rain intensity and clock state (paused, faked TOD, time ratio, time jumps); 0 = off |
| `mwp_cvar <name> [value]` | Read a cvar, or set it and read it back |
| `mwp_hold <profile> [every_h=1] [blend=3600]` | Re-apply a profile every few game hours; 0 = off |
| `mwp_partial <A> <B> <C> [at] [blend_h] [blendC_h]` | Start a blend to C while A → B is still running |
| `mwp_rain <value> [ramp_min] \| off \| steps [hold_s]` | Rain override spike (`wh_env_RainIntensityOverride`) that logs the read-back and the rain amount every 5 s |
| `mwp_look [snap\|mark\|diff\|reset\|watch [sec]\|series <cvar> <v1> ..]` | Look cvars vs. graphics menu, cvar change watch, value series with one screenshot per value |
| `mwp_shot [now\|test\|<game_min>\|delay <s>\|method\|partial]` | Screenshots (`r_GetScreenShot 1`), logged with time, blend phase and rain |
| `mwp_snd list\|play\|stop\|rtpc\|rtpcp` | Sound spike: vanilla ATL triggers on the player, and RTPCs |

### MoodyBench (`src/bench`, mod id `moodybench`, tag `[MoodyBench]`)
A fair A/B frame-time logger. It switches a cvar back and forth between two values (A B A B … A) and records frame times for each phase. Each B phase is compared with the mean of the A phases on either side, which cancels out slow drift. Phases in which the camera moves are marked invalid, so stand still and do not look around during a run.

| Command | What it does |
|---|---|
| `mb_ab <cvar> <A> <B> [phaseSec=6] [pairs=6]` | A/B run on any cvar; the original value is restored afterwards |
| `mb_watch [sec]` | Raw logger: fps, mean / p95 / p99 frame time, pitch, rain, hour and position per interval; 0 = off |
| `mb_stop` | Abort the run and restore the cvar |
| `mb_start [phaseSec] [pairs]`, `mb_mode <original\|adaptive\|debug>` | Presets for the adaptive cloud prototype, whose shader reads its mode from `r_VolumetricCloudsRaymarchStepNum % 4` |

Example: `mb_ab r_VolumetricCloudsRaymarchStepNum 96 64 8 6`. A negative delta means B is faster. If there is no difference, the game may be CPU-limited.

## Build & install
Python 3.10+ (standard library only). Close the game first, because it locks mod paks:
```powershell
python -I tools/build_mod.py all --game "C:\Program Files (x86)\Steam\steamapps\common\KingdomComeDeliverance2"
```
- `probe`, `bench` or `all` builds `dist\<modid>\`, installs it as `Mods\<modid>` and adds it to `mod_order.txt`.
- `--no-install` only builds. `--uninstall` removes the mod folder and its `mod_order.txt` line.
- The game folder can also come from the environment variable `KCD2_GAME`.

## Repository layout
| Path | Purpose |
|---|---|
| `src/probe/` | MoodyWeatherProbe: `moodyweatherprobe.lua` + `mod.manifest` |
| `src/bench/` | MoodyBench: `moodybench.lua` + `mod.manifest` |
| `tools/build_mod.py` | Pack and install a tool |

No Warhorse game files are stored here.
