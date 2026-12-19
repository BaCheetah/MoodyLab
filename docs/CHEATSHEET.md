# Moody cheat sheet

Console commands and test recipes that have already been used for the Moody mods (KCD2). Open the console with `~`. Every tool logs to `<game>\kcd.log`, which is written live and can be read while the game runs. Measured results are in [MoodyWeather findings](https://github.com/BaCheetah/MoodyWeather/blob/main/docs/FINDINGS.md); `§n` below refers to a section there.

- [Setup](#setup)
- [Commands](#commands): director `mw_*`, probe `mp_*`, bench `mb_*`, shot `ms_*`, MoodyRain debug
- [Test recipes](#test-recipes)
- [Gotchas](#gotchas)
- [Useful profiles and values](#useful-profiles-and-values)

## Setup

Close the game before every build, because it locks the mod paks.

```powershell
# MoodyLab tools (probe + bench + shot) into Mods\ and mod_order.txt
python -I tools/build_mod.py all --game "<game>"
python -I tools/build_mod.py probe --uninstall --game "<game>"   # remove again

# MoodyWeather director (in the MoodyWeather repo)
python -I tools/build_mod.py director --game "<game>"
python -I tools/weather_sim.py            # after every tuning-table change

# MoodyRain (in the MoodyRain repo; engine pak, needs the KCD2 Mod Tools)
python -I tools/build.py --game "<game>" --modtools "<KCD2Mod>"       # release pak
python -I tools/build_dev.py --game "<game>" --modtools "<KCD2Mod>"   # dev pak with MoodyRainTuning.cfi
"MoodyRain Tuner.cmd"                                                 # slider GUI, Build & Install
```

`--game` can be left out if the environment variable `KCD2_GAME` is set. After loading, check `kcd.log` for each tool's `loaded` line, because Lua syntax errors only show up in game.

## Commands

### MoodyWeather director (`mw_*`, tag `[MoodyWeather]`)
| Command | Use |
|---|---|
| `mw_status` | Situation, profile, next change, drizzle and back-off state |
| `mw_set <profile> [blend_h]` | Set the weather now (the director keeps holding it) |
| `mw_next` | Move on to the next weather of the chain now |
| `mw_regime <high\|warm\|cold\|rear\|inversion>` | Force the weather situation |
| `mw_lock [0\|1]` | Hold the current weather |
| `mw_drizzle [on\|off\|now]` | Drizzle on grey dry profiles; `now` starts one at once |
| `mw_off` / `mw_on` | Hand the weather to vanilla / take it back (survives loads) |

Turn the director off with `mw_off` before probe experiments, otherwise it re-applies its profile every game hour.

### MoodyProbe (`mp_*`, tag `[MoodyProbe]`)
| Command | Use |
|---|---|
| `mp_dump` | List the `EnvironmentModule` / `Calendar` API and the weather cvars |
| `mp_set <profile> [blend=0] [force=1] [rebuild=1]` | `BlendTimeOfDay` directly; blend is in game seconds (3600 = 1 game h) |
| `mp_watch [sec]` | Every `sec` real s: game time, rain, `IsWorldTimePaused`, faked TOD, time ratio, time-jump marks; `0` = off |
| `mp_cvar <name> [value]` | Read a cvar, or set it and read it back |
| `mp_hold <profile> [every_h=1] [blend=3600]` | Re-apply a profile every N game hours; `0` = off |
| `mp_partial <A> <B> <C> [at=0.5] [blend_h=1] [blendC_h=1]` | Set A, blend to B, and at `at` of that blend start a blend to C; logs every 5 s; `0` = off |
| `mp_rain <value> [ramp_min]` | Set `wh_env_RainIntensityOverride` (with a linear ramp over `ramp_min` real minutes) and log every 5 s |
| `mp_rain steps [hold_s=45]` | Step through 0.005 / 0.01 / 0.02 / 0.03 / 0.1 / 0.35, one screenshot per step |
| `mp_rain off` | Override back to -1 (rain fades out on its own) |
| `mp_look snap` / `mark` / `diff` / `reset` | Read look cvars / multiply them by 1.1 / report which ones changed / write the bases back |
| `mp_look watch [sec=2]` | Log every change of look, quality and `Cutscene.cfg` cvars |
| `mp_look series <cvar> <v1> <v2> ..` | Step a cvar through the values with one screenshot each, then restore it |
| `mp_shot` / `mp_shot now` | One screenshot after the delay / at once |
| `mp_shot test` | Two shots 5 s apart, one per capture method (exec / cvar) |
| `mp_shot <game_min>` | Screenshot series every N game minutes; `0` = off |
| `mp_shot delay <s>` | Delay before typed shots (default 5 real s, enough to close the console) |
| `mp_beat [sec]` | Heartbeat line `BEAT` every 60 s (starts by itself on game start / load); `0` = off |
| `mp_note <text>` | `NOTE #n` with your text and the full state, screenshot after the shot delay |
| `mp_snd list` | Resolve ATL trigger / RTPC ids (proves nothing: unknown names get an id too) |
| `mp_snd play <trigger>` / `stop [trigger]` | Play or stop an ATL trigger on the player |
| `mp_snd rtpc <name> <v> [hold_s]` | Set a global RTPC (held for `hold_s`, re-set every 0.5 s) |
| `mp_snd rtpcp <name> <v> [hold_s]` | Set the same RTPC on the player's proxy (this drives your own triggers) |
| `mp_snd occl Ignore\|SingleRay\|MultiRay` | Occlusion mode of the player's proxy |
| `mp_snd offset <x> <y> <z>` | Move the player's proxy (`0 0 1.7` = head height) |

### MoodyShot (`ms_*`, tag `[MoodyShot]`)
| Command | Use |
|---|---|
| F10 (with `tools/snap.ahk` running) | HDR shot + game state into `captures/snap/<date>/` |
| `ms_status` | Poll state, answered requests |
| `ms_poll <ms>` | Request poll interval (default 1000, at least 250); `0` = off |

### MoodyBench (`mb_*`, tag `[MoodyBench]`)
| Command | Use |
|---|---|
| `mb_ab <cvar> <A> <B> [phaseSec=6] [pairs=6]` | A/B frame-time run (A B A … A, 1.5 s warm-up per phase), restores the cvar |
| `mb_watch [sec=2]` | fps, mean / p95 / p99 frame time, pitch, rain, hour and position per interval; `0` = off |
| `mb_stop` | Abort and restore the cvar |
| `mb_start [phaseSec] [pairs]` | Cloud prototype only: `r_VolumetricCloudsRaymarchStepNum` base vs. base + 1 |
| `mb_mode original\|adaptive\|debug` | Cloud prototype only: switch the mode (step count % 4) |

How to read the result: `delta B-A` is the paired median, and negative means B is faster. Phases marked `INVALID` had camera movement (more than 0.3 m or 3°). If there is no difference, the game may be CPU-limited.

### MoodyRain debug (dev pak)
- Set `MR_DEBUG_VIEW 1` in the tuner, then Build & Install. This shows a red crosshair and two rows in the top left:
  - Row 1: sky fraction · Lsky×1000 · relN · dayW.
  - Row 2: fly-by speed `spd` · bloom average/avgLum · avgLum×1000 · `p1.y`.
- `p1.y` = 8 × engine rain intensity (§17). Scene rain is only drawn from about 0.16 upwards (intensity 0.02).
- Every look change needs a rebuild and a game restart. Live reload does not work.

### OBS / HDR review (`tools/obs_ws.py`, `tools/hdr_view.py`)
Run from the repo root while OBS records the game (Rec.2100 PQ). Output goes to `captures/` (git-ignored).

| Command | What it does |
|---|---|
| `python -I tools/obs_ws.py shot -w 1280` | Quick look: SDR PNG of the "Game Capture" source (~0.5 s, ~1.6 MB), tone-mapped by OBS |
| `python -I tools/obs_ws.py shot -w 1280 --nits` | The same plus a 1 s recording: `<name>_view.png` and exact nits stats, recording deleted |
| `python -I tools/obs_ws.py series 2 30 -w 1280` | 30 quick looks, one every 2 real s |
| `python -I tools/obs_ws.py clip 3 --frames 1` | 3 s HDR recording, a review PNG + nits stats per second, recording deleted afterwards (`--keep` keeps it) |
| `python -I tools/hdr_view.py <clip> --at <s> --false` | One frame + false-colour nits map |

Use the clip for brightness, highlights and colour (real nits); use `shot` / `series` for composition and timing.

## Test recipes

Each recipe gives its setup, the commands, what to watch, and the result so far.

### Long play runs (notes for Claude)
- Setup: probe installed, `log_IncludeTime = 1` in `user.cfg` (every `kcd.log` line gets the real time).
- The probe logs a `BEAT` line every 60 s by itself. When you see something, type `mp_note <what you see>` and close the console (screenshot after 5 s).
- After a crash: the game copies the old `kcd.log` into `LogBackups\` on the next start (`kcd Build(0) <date> (<start time>).log`). Report the rough real time and what happened; the last `BEAT` lines give the state.

### Crash hunting (memory + Lua panic)
- Setup: Steam launch option `-lua_storedebug 1` (Lua debug info, so a `PANIC: unprotected error during Lua-API call` names the script and line; costs some Lua memory and load time, remove it when done). Before starting the game: `python -I tools/memwatch.py` in a terminal, leave it running.
- After a crash: the CSV in `notes/memwatch/` shows whether commit grew steadily (leak) or jumped at a `load`; `kcd.log`'s footer (or `LogBackups\`) has the panic text. The BugSplat dump sits as an NTFS stream on `%TEMP%\Kingdom Come` (the colon in its name), readable as `"...\Temp\Kingdom Come: Deliverance II<id>.dmp"`.
- Crash catcher: once the game runs, `python -I tools/crashcatch.py --sample 300` (does it find the `lua_State`?) and `--scan` (Lua errors that already happened silently); for the session `python -I tools/crashcatch.py` in a second terminal next to memwatch. After a crash the report is in `notes/crashcatch/`. Lua off the main thread: `python -I tools/crashcatch.py --guard` with a save loaded, then open the menus / inventory / trade, talk to NPCs; every `GUARD:` line names a thread other than `Main` that touched Lua (details in `notes/crashcatch/<time>_guard.txt`). Stop with Ctrl+C or `notes/crashcatch/STOP`, never by killing it. Old `kcd.log`s are in `<game>\logbackups\`.
- Result so far: six crashes on 2026-12-08, Lua panics with and without kcd2db and Frame Generation (MoodyWeather FINDINGS §28).

### Weather switching
| Question | Commands | Result |
|---|---|---|
| Instant weather incl. clouds and rain | `mp_set foggy_storm 0 1 1` | Fog, storm clouds and rain at once; rain 0.39 after 5 s (§1, §1d) |
| Switch without a cloud rebuild | `mp_set foggy_storm 1 0 0` | Light and fog switch at once, but clouds only drift in after ~30 s and rain comes late (§1b) |
| Smooth blend | `mp_set cloudless_sunny 3600 0 0` (after an instant storm) | Smooth transition over ~4–5 real min; `force=1` looks the same (§1b) |
| Does vanilla take over? | `mp_set cloudless_sunny 3600 1 0`, `mp_watch 10`, then 2× time skip | Yes: a new profile within ≤ 10 game h. Our profile is not sticky (§1c) |
| Hold the weather | `mp_hold foggy_storm 1` + time skips | Storm held for 23.5 game h with no visible jump. Re-applying works (§1f) |
| Mix profiles | `mp_partial cloudless_sunny foggy_storm cloudless_sunny 0.5 1 1` | Smooth turn with no pop. Rain lags the sky by 0.1–0.5 game h (§9) |
| Half storm into fog | `mp_partial cloudless_sunny foggy_storm foggy_drizzly_B 0.5 1 1` | Very dense fog with only a trace of rain (§9) |
| Quest weather | Load a quest scene (e.g. the Semine wedding), `mp_watch 10`, `mp_set foggy_storm 0 1 1` | Quests don't protect their weather. `IsWorldTimePaused()` = true during the scene is the back-off signal (§1d) |
| Screenshot series in play | `mp_shot 15` (every 15 game min) while playing / skipping time | Good for reviewing a whole day afterwards. At most 1 file per second (§10) |

### Rain override and drizzle
| Question | Commands | Result |
|---|---|---|
| Visibility threshold per step | `mw_off`, `mp_set semicloudy_clear 0 1 1` (dry), `mp_rain steps` | First drops at ~0.01–0.02, puddles at 0.1, a clear jump at 0.35. After `off` the rain decays ×0.6 per 5 s (§12) |
| Soft onset | `mp_rain 0.03 30` (ramp), later `mp_rain off` | The ramp looks believable. 0.03 already sounds like light rain. From low values the end is abrupt, so ramp down as well (§12) |
| Invisible band | `mp_rain 0.006` | No rain to see, but NPCs comment on rain (§17) |
| Intensity vs. MoodyRain | MoodyRain dev pak with `MR_DEBUG_VIEW 1`, then `mp_rain steps` | `p1.y = 8 × intensity`; nothing is drawn at ≤ 0.01 (§17) |
| Director drizzle | `mw_set cloudy_no_rain_B 0`, `mw_drizzle now`, later `mw_set summer_overcast_B` | Visible after ~50 real s. A weather change ramps the drizzle down cleanly (§16) |
| **Open:** override + engine rain, replace or add? | `mp_rain 0.05`, then `mp_set summer_overcast_B 600 0 0` | Not measured yet (PLAN spike 0.4 c/d) |

### Look cvars, menu, cutscenes
| Question | Commands | Result |
|---|---|---|
| Does the graphics menu reset look cvars? | `mp_look mark` → change a menu setting → `mp_look diff` (after each change) → `mp_look reset` | No: 8 kept, 0 reset in three menu changes (§13b) |
| What do cutscenes / sleep / quest scenes change? | `mp_look watch`, then play a stretch with a cutscene and some sleep | No look cvar changes. A quest scene writes the rain override briefly. Sleep sets `sys_MaxFPS` to 120 (§15) |
| Effect of a cvar | `mp_look series e_svoTI_SkyColorMultiplier -0.4 -1.6 0 0.8` (outdoors, evening) | The magnitude is the sky-light strength and 0 means black. The strongest look lever so far (§14) |
| Read / set one cvar | `mp_cvar wh_env_RandomPresetDelay 10000` | Writes from mod Lua work without devmode (§1e) |

### Sound
| Question | Commands | Result |
|---|---|---|
| Does a trigger play on the player? | `mp_snd play f_water_drops` | Yes, one drop per call (§18) |
| Own rain sound | Dry weather, `mp_snd play rain`, `mp_snd rtpcp rain_intensity 0.05`, `mp_snd stop` | 0.05 sounds best as drizzle, but only without engine rain (§18) |
| Next to engine rain | `mp_rain 0.02` + own `rain` instance, `occl Ignore`, `offset 0 0 1.7` | Drops out while turning at every value: an instance limit, not occlusion (§18) |
| Mute the engine rain | `mp_snd rtpc rain_intensity 0 30`, `mp_cvar wh_env_DisableRainController 1` | No effect. Reset to 0 afterwards (§18) |

### Frame time
| Question | Commands | Notes |
|---|---|---|
| Cost of a cvar | Stand still, then `mb_ab <cvar> <A> <B> 8 6` | ~1.5 min per run. Do not move or turn the camera, and do not open menus |
| Cloud prototype A/B | Prototype pak installed, look at the sky, `mb_start 6 6` | `mb_mode debug` shows the adaptive regions in colour |
| Rough fps log while playing | `mb_watch 2` | One line per 2 s with position, pitch and rain |

## Gotchas
- **Timers do not survive loading a save**: start `mp_watch`, `mp_hold`, `mp_shot` series and `mb_watch` again after every load. The director re-arms its timer by itself.
- **Time skips**: rain intensity freezes during a skip (time ratio ~44–100 instead of 15). A skip is still a valid way to fast-forward weather (§1c).
- **Console input gets mangled sometimes** (`Set 'foggy' ...`). Check the echoed line in the log; an unknown profile name does nothing.
- **Screenshots**: saved to `Saved Games\kingdomcome2\screenshots\screenshot_YYMMDD_HHMMSS.jpg` at 2560×1440. An open console ends up in the shot, so use the delay. Shrink them before reading them: `ffmpeg -i in.jpg -vf scale=800:-1 out.jpg`. Match files by time, not by count.
- **Screenshots with HDR output on** (`r_HDROutput 1`): `r_GetScreenShot` writes the HDR frame into the 8-bit JPG without tone mapping, so everything above SDR white clips (2026-12-02: 64 % pure white in a noon shot vs. 9.7 % in SDR, same spot). Such shots do not show what the HDR screen shows. There is no JPG quality cvar (fixed `ScreenShot_*.jpg`, 1.5–6 MB each).
- **Engine HDR capture is broken**: `wh_r_HDRCaptureFileFormat EXR|JXR` + `r_HDRCapture 1` logs "Taking an HDR screen shot" and creates `Saved Games\kingdomcome2\hdrcaptures\`, but writes no file (tested in SDR and HDR, 2026-12-02).
- **Do not use `e_ScreenShot` for `mp_shot`**: the multi-frame high-res shot (`e_ScreenShotWidth/Height`) wrote `screenshots\HiRes\00000.tga` (uncompressed, 2.7 MB at 1280×720, TGA despite JPG) and killed the open console.
- **HDR review path**: OBS (Rec.2100 PQ, P010) records clean HDR; frames from those recordings can be measured and converted for review. Under HDR, use OBS instead of `mp_shot`. Quick still: `python -I tools/obs_ws.py shot -w 1280` (add `--nits` for exact nits from a 1 s recording). Sky and clouds show there where `r_GetScreenShot` gave a pure white sky even at 19.3 h (2026-12-04). Since the Game Capture source runs on Rec.2100 PQ (`rgb10a2_space = 2100pq`, 2026-12-04), OBS tone-maps the source screenshot to SDR itself (about gamma 2.2 + Reinhard, ~245 nits = 1.0; highlights never reach 255): look at the PNG as it is. The old `--pq` decode read it as PQ and showed ~4x the real nits; it now refuses.
- **Director vs. probe**: the director re-applies its profile every game hour, so run `mw_off` before probe weather tests and `mw_on` afterwards.
- **Rain override is not saved**: after a restart it reads -1 again, so a crash mid-test leaves nothing behind (§12).
- **No key binding from the console**: `WHGame.dll` (1.5) holds the string `bind` only in its OpenSSL part (checked 2026-12-19), so a hotkey has to come from outside (AutoHotkey) and reach Lua through a polled file, as MoodyShot does.
- **Optional arguments** use `%line`: a missing argument falls back to its default, and nothing is refused.
- **Builds** with the game running fail on purpose (the pak is locked).

## Useful profiles and values
- **Dry / clear**: `cloudless_sunny`, `semicloudy_clear`, `cloudy_no_rain_B`.
- **Grey**: `summer_overcast`, `summer_overcast_B`, `foggy_drizzly_B` (dense fog).
- **Wet**: `cloudy_frequent_showers`, `foggy_storm`, `foggy_storm_no_rain` (passing storm).
- **Rain override**: drawn from > 0.01; drizzle band 0.015–0.03; puddles at 0.1; heavy rain at 0.35.
- **MoodyRain `p1.y`**: drizzle 0.12–0.24, light rain ~0.8, rain 4–5.7, downpour ~8.
- **Time ratio**: 15 normal, ~44–50 time skip, ~108 sleeping.
