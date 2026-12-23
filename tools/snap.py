r"""snap.py - one HDR shot of the running game through OBS, with everything known about the moment next to it.

  python -I tools/snap.py [--game <KCD2 folder>] [-d DIR] [--no-hdr] [--note TEXT]
  tools/snap.ahk binds it to a key (AutoHotkey v2, only while the game is in front).

Writes into captures/snap/<date>/ (git-ignored):
  <time>.png    OBS source screenshot: the SDR view image (OBS tone-maps the HDR game into it)
  <time>.avif   the HDR picture: one frame of a ~1 s OBS recording, 10 bit BT.2020 PQ (the recording is deleted)
  <time>.json   game state from the MoodyShot mod (time, weather director, rain, wind, camera, player, nearest
                places, look / quality cvars), nits statistics of the HDR frame, the last MoodyWeather log lines,
                the loaded save, installed Moody paks (SHA-256) and mods
captures/snap/snap.log gets one line per shot; when something is missing, the reason follows there after a "!" and
in the json under "problems". No sounds (user decision).

The state needs the mod (tools/build_mod.py shot). Without it, or while the game is paused or in the main menu
(script timers stand still there), the json still holds everything that does not come from the mod.
OBS: websocket server on, Game Capture on Rec.2100 PQ, recording on Rec.2100 PQ (README). A recording that is
already running is left alone; the shot then has no .avif.
Standard library + numpy (nits) + ffmpeg on PATH.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import obs_ws  # noqa: E402

IN_FILE = 'moodyshot_in.lua'
REC_LEAD = 0.3          # recording before the PNG is taken, so that its moment is in the file
REC_TAIL = 0.3
STATE_TIMEOUT = 8.0     # the mod polls once per second, the game may flush its log a few seconds late
CVARS = '''
r_HDROutput r_HDRUIBrightness r_HDRTonemappingPeakNitsOverrideWH r_HDRTonemappingContrastWH
r_HDRTonemappingShadowWH r_HDRTonemappingLinearStartWH r_HDRTonemappingLinearLengthWH r_HDREyeAdaptationMode
r_HDRBloom r_HDRGrainAmount r_HDRVignetting r_Gamma r_Brightness r_Contrast r_Sharpening r_ColorGrading
r_MotionBlur r_DepthOfField r_AntialiasingMode r_Width r_Height r_Fullscreen r_WindowType sys_MaxFPS
r_SuperResolution_Mode r_SuperResolution_NVIDIA_DLSS_QualityMode r_SuperResolution_NVIDIA_DLSS_Preset
r_SuperResolution_AMD_FSR_QualityMode r_SuperResolution_INTEL_XeSS_QualityMode r_SuperResolution_Sharpness
r_VolumetricClouds r_VolumetricCloudsRaymarchStepNum r_VolumetricCloudsShadowResolution
r_VolumetricCloudsTemporalReprojection r_VolumetricFogTexScale r_VolumetricFogTexDepth r_FogShadows
r_Rain r_RainAmount r_RainMaxViewDist r_RainDistMultiplier e_svoTI_SkyColorMultiplier e_svoTI_Saturation
e_svoTI_DiffuseAmplifier e_svoTI_IndoorSkyMultiplier e_svoTI_IndoorSunMultiplier
r_ssdoAmountAmbient r_ssdoFadeoutBegin r_ssdoFadeoutEnd
e_ViewDistRatio e_TimeOfDay cl_fov
sys_spec_Full sys_spec_GlobalIllumination sys_spec_Light sys_spec_ObjectDetail sys_spec_Particles
sys_spec_PostProcessing sys_spec_Shading sys_spec_Shadows sys_spec_Texture sys_spec_TextureResolution
sys_spec_Vegetation sys_spec_VolumetricEffects
wh_env_WeatherUpdateEnabled wh_env_RandomPresetDelay wh_env_RainCurrentAmount wh_env_RainIntensityOverride
wh_env_DisableRainController wh_env_RainThreshold wh_env_RainWindStrength wh_env_CloudDensitySaturationValue
wh_env_LocalCloudinessPeak wh_env_LightningThreshold wh_sys_LastLoadedSave
'''.split()


# ------------------------------------------------------------------------------------------------ the game

def log_size(path):
    try:
        with open(path, 'rb') as f:
            return f.seek(0, 2)     # os.path.getsize lags for a file another process keeps open
    except OSError:
        return 0


def write_request(game, text):
    path = os.path.join(game, IN_FILE)
    with open(path + '.tmp', 'w', encoding='utf-8', newline='\n') as f:
        f.write(text)
    for _ in range(50):     # the game may have the file open for a moment
        try:
            return os.replace(path + '.tmp', path)
        except PermissionError:
            time.sleep(0.02)
    raise OSError('could not replace ' + path)


def ask(game, rid):
    names = ', '.join('"%s"' % c for c in CVARS)
    write_request(game, 'return { "%s", { %s } }\n' % (rid, names))


def parse_state(text):
    """"a.b=1 ;; a.c=x" -> {"a": {"b": 1, "c": "x"}}; vectors become lists."""
    out = {}
    for item in text.split(' ;; '):
        key, eq, raw = item.partition('=')
        if not eq:
            continue
        group, _, name = key.partition('.')
        try:
            parts = [float(p) for p in raw.split()]
            value = {'true': True, 'false': False}.get(raw, raw)
            if len(parts) == 1:
                value = int(raw) if re.fullmatch(r'-?\d+', raw) else parts[0]
            elif len(parts) == 3:
                value = parts
        except ValueError:
            value = {'true': True, 'false': False}.get(raw, raw)
        out.setdefault(group, {})[name or group] = value
    return out


def read_answer(log, start, rid, deadline):
    """The mod's answer to request rid, or None. Reads the whole tail every time: it is a few lines."""
    rx = re.compile(r'\[MoodyShot\] ([PR])\t%s\t([^\r\n]*)' % re.escape(rid))
    while True:
        with open(log, 'rb') as f:
            f.seek(start if log_size(log) >= start else 0)      # a restarted game has a new, shorter log
            found = rx.findall(f.read().decode('utf-8', 'replace'))
        if found and found[-1][0] == 'R':
            return parse_state(''.join(part for _, part in found))
        if time.time() > deadline:
            return None
        time.sleep(0.2)


def weather_log(log, count=15):
    try:
        with open(log, encoding='utf-8', errors='replace') as f:
            return [l.strip() for l in f if '[MoodyWeather]' in l][-count:]
    except OSError:
        return []


def lut_look(log, at=None):
    """Look and shadow depth MoodyLUT had set at the clock time `at` (HH:MM:SS, the moment of the picture: looks get
    switched while the shot is still being written), or None. Needs log_IncludeTime 1; without it the last ones."""
    try:
        with open(log, encoding='utf-8', errors='replace') as f:
            lines = [l for l in f if '[MoodyLUT]' in l]
    except OSError:
        return None
    if not any('loaded' in l for l in lines):
        return None
    base = re.findall(r'base look (\w+)', ''.join(lines))      # built into the weather charts; before: vanilla
    out = {'look': '0 ' + (base[-1] if base else 'vanilla'), 'shadows': 'vanilla'}
    for l in lines:
        m = re.search(r'(?:<(\d\d:\d\d:\d\d)> )?\[MoodyLUT\] (look|shadows) (.+)', l)
        if m and not (at and m.group(1) and m.group(1) > at):
            out[m.group(2)] = m.group(3).strip()
    return out


def save_info(state):
    """Header fields of the save the session started from."""
    name = str((state or {}).get('cvar', {}).get('wh_sys_LastLoadedSave', ''))
    if not name:
        return None
    path = name.replace('%USER%', os.path.join(os.path.expanduser('~'), 'Saved Games', 'kingdomcome2'))
    info = {'file': os.path.basename(name.replace('\\', '/'))}
    try:
        with open(path, 'rb') as f:
            head = f.read(1024)[8:]
        fields = {k.decode(): v.decode('utf-8', 'replace') for k, v in re.findall(rb'(\w+)="([^"]*)"', head)}
        info.update({k: fields[k] for k in ('LevelName', 'SaveType', 'SaveTime', 'UIDescription') if k in fields})
    except OSError:
        pass
    return info


def sha256(path):
    with open(path, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def installed(game):
    out = {'engine_paks': {}, 'moody_mods': {}, 'mod_order': []}
    try:
        with open(os.path.join(game, 'Data', 'pak.cfg'), encoding='utf-8', errors='replace') as f:
            paks = re.findall(r'(?im)^!?engine\\(\S+\.pak)', f.read())
    except OSError:
        paks = []
    vanilla = {'engine.pak', 'shaders.pak', 'shadersbin.pak', 'shadercache.pak'}
    for name in paks:
        path = os.path.join(game, 'Engine', name)
        if name.lower() not in vanilla and os.path.exists(path):
            out['engine_paks'][name] = {
                'sha256': sha256(path), 'bytes': os.path.getsize(path),
                'modified': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(os.path.getmtime(path)))}
    try:
        with open(os.path.join(game, 'Mods', 'mod_order.txt'), encoding='utf-8', errors='replace') as f:
            out['mod_order'] = [l.strip() for l in f if l.strip()]
    except OSError:
        pass
    for mod in out['mod_order']:
        if not mod.startswith('moody'):
            continue
        try:
            with open(os.path.join(game, 'Mods', mod, 'mod.manifest'), encoding='utf-8') as f:
                m = re.search(r'<version>([^<]*)', f.read())
            out['moody_mods'][mod] = m.group(1) if m else '?'
        except OSError:
            pass
    return out


# ------------------------------------------------------------------------------------------------ the picture

def capture(obs, source, base, hdr, problems):
    """PNG + (with hdr) a short recording around it. Returns (png, recording or None, how many seconds before the
    end of the recording the PNG was taken)."""
    recording = False
    if hdr:
        if obs.req('GetRecordStatus').get('outputActive'):
            problems.append('OBS is already recording: no HDR picture, the recording was left alone')
        else:
            obs.req('StartRecord')
            recording = True
            time.sleep(REC_LEAD)
    t0 = time.time()
    png = rec = None
    try:
        png, _ = obs_ws.shot(obs, source, 0, base + '.png')
    except (OSError, RuntimeError) as e:
        problems.append('OBS screenshot failed: %s' % e)
    before_end = 0.0
    if recording:
        time.sleep(max(0.0, t0 + REC_TAIL - time.time()))
        before_end = time.time() - t0
        rec = obs.req('StopRecord').get('outputPath')
    return png, rec, before_end


def video_seconds(path):
    out = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', path],
                         capture_output=True, text=True, check=True).stdout
    return float(out)


def nits_stats(rgb):
    import numpy as np
    import hdr_view
    nits = hdr_view.luminance(np.maximum(hdr_view.pq_to_nits(rgb) @ hdr_view.BT2020_TO_709.T, 0))
    q = np.percentile(nits, [1, 50, 90, 99, 99.9])
    out = {k: round(float(v), 2) for k, v in zip(('p1', 'median', 'p90', 'p99', 'p99.9'), q)}
    out['max'] = round(float(nits.max()), 1)
    out['mean'] = round(float(nits.mean()), 2)
    for t in (203, 400, 1000):
        out['percent_above_%d' % t] = round(float((nits > t).mean()) * 100, 3)
    return out


def hdr_picture(rec, before_end, out):
    """One frame of the PQ recording as 10-bit AVIF + its nits. Deletes the recording once both exist."""
    import hdr_view
    if not obs_ws.wait_closed(rec):
        raise RuntimeError('recording still busy, kept: ' + rec)
    at = max(0.0, video_seconds(rec) - before_end)     # from the end: OBS starts recording with some delay
    rgb, trc, prim = hdr_view.read_video_frame(rec, at)
    if trc != 'smpte2084' or prim != 'bt2020':
        raise RuntimeError('recording is %s / %s, not BT.2020 PQ (OBS colour settings), kept: %s' % (prim, trc, rec))
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-ss', '%.3f' % at, '-i', rec, '-frames:v', '1', '-an',
                    '-c:v', 'libaom-av1', '-still-picture', '1', '-crf', '8', '-cpu-used', '6', '-row-mt', '1',
                    '-pix_fmt', 'yuv420p10le', '-color_primaries', 'bt2020', '-color_trc', 'smpte2084',
                    '-colorspace', 'bt2020nc', '-color_range', 'tv', out], check=True, capture_output=True)
    if not os.path.getsize(out):
        raise RuntimeError('empty AVIF, recording kept: ' + rec)
    stats = nits_stats(rgb)
    os.remove(rec)
    return stats


# ------------------------------------------------------------------------------------------------ command line

def snap(a, problems):
    started = time.time()
    folder = os.path.join(a.dir, time.strftime('%Y-%m-%d', time.localtime(started)))
    os.makedirs(folder, exist_ok=True)
    base = os.path.abspath(os.path.join(folder, time.strftime('%H%M%S', time.localtime(started))
                                        + '_%03d' % (started * 1000 % 1000)))
    rid = str(int(started * 1000))
    log = os.path.join(a.game, 'kcd.log')
    start = log_size(log)
    data = {'taken': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(started)), 'note': a.note,
            'files': {}, 'problems': problems}
    asked = False
    try:
        # connect first: the request and the picture then lie within about a second of each other
        obs = obs_ws.OBS(password=os.environ.get('OBS_WS_PASSWORD') or obs_ws.config_password())
        try:
            ask(a.game, rid)
            asked = True
        except OSError as e:
            problems.append('no request to the game: %s' % e)
        png, rec, before_end = capture(obs, a.source, base, not a.no_hdr, problems)
        if png:
            data['files']['sdr_view'] = os.path.basename(png)
        if rec:
            try:
                data['nits'] = hdr_picture(rec, before_end, base + '.avif')
                data['files']['hdr'] = os.path.basename(base + '.avif')
            except (OSError, RuntimeError, ImportError, subprocess.SubprocessError) as e:
                detail = (getattr(e, 'stderr', None) or b'')
                if isinstance(detail, bytes):
                    detail = detail.decode('utf-8', 'replace')
                problems.append('HDR picture failed: %s %s' % (e, detail[-300:]))
    except (OSError, RuntimeError, SystemExit) as e:
        problems.append('OBS (running, websocket server on?): %s' % e)
        if not asked:
            try:
                ask(a.game, rid)
                asked = True
            except OSError:
                pass
    state = None
    if asked:
        try:
            state = read_answer(log, start, rid, time.time() + STATE_TIMEOUT)
        except OSError as e:
            problems.append('kcd.log: %s' % e)
        finally:
            write_request(a.game, 'return {}\n')    # withdrawn: never answered late
        if state is None:
            problems.append('no answer from the MoodyShot mod (installed? game paused or in the main menu?)')
    data['game'] = state
    data['save'] = save_info(state)
    data['weather_log'] = weather_log(log)
    data['lut'] = lut_look(log, data['taken'][11:])
    data['installed'] = installed(a.game)
    with open(base + '.json', 'w', encoding='utf-8', newline='\n') as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    return base


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--game', default=os.environ.get('KCD2_GAME'), help='KCD2 folder (default: $KCD2_GAME)')
    ap.add_argument('-d', '--dir', default=os.path.join(os.path.dirname(HERE), 'captures', 'snap'))
    ap.add_argument('-s', '--source', default='Game Capture', help='OBS source')
    ap.add_argument('--no-hdr', action='store_true', help='PNG and state only, no recording')
    ap.add_argument('--note', default='', help='text for the json')
    a = ap.parse_args()
    if not a.game or not os.path.isdir(a.game):
        sys.exit('No game folder: pass --game <KCD2 folder> or set KCD2_GAME.')
    os.makedirs(a.dir, exist_ok=True)
    problems = []
    try:
        line = snap(a, problems)
    except Exception:       # started from a hotkey nobody sees a traceback: keep it in the log
        problems.append(traceback.format_exc())
        line = 'failed'
    text = '%s %s%s' % (time.strftime('%Y-%m-%d %H:%M:%S'), line, ''.join('\n  ! ' + p for p in problems))
    print(text)
    with open(os.path.join(a.dir, 'snap.log'), 'a', encoding='utf-8') as f:
        f.write(text + '\n')
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
