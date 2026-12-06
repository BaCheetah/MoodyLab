"""artifacts.py - find visual artifacts in game shots, clips and frame sequences (numpy + ffmpeg on PATH).

  python -I tools/artifacts.py horizon IMG...           A1: flat uniform band under a long straight sky edge
  python -I tools/artifacts.py flicker CLIP [--fps 15]  A3: small persistent hot spots of frame-to-frame change
                                                        with a still camera (shadow / thin geometry flicker)
  python -I tools/artifacts.py pops DIR|CLIP [--fps N]  A2 / A4 / A5: one-frame spikes in a few tiles (pops),
                                                        one-frame steps of the whole frame's mean (snaps), and
                                                        a strip of the upper image band over time (fade-ins)
  python -I tools/artifacts.py selftest                 synthetic input: a band, a flickering line, a pop, a snap

Every command prints one JSON object per input (score, where, details) and writes evidence images next to the
input or into --out. Scores are heuristics for sorting a review; a human (or reviewer model) looks at the
evidence before anything is called an artifact. Works on 8-bit decodes: PQ clips are read as their code values,
which is fine for relative changes and edges, not for nits (hdr_view.py does nits).
"""
import argparse
import glob
import json
import os
import subprocess
import sys

import numpy as np

W, H = 640, 360  # analysis grid


# ---------------------------------------------------------------- reading

def probe(path):
    out = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                          'stream=width,height', '-of', 'json', path], capture_output=True, text=True, check=True)
    s = json.loads(out.stdout)['streams'][0]
    return s['width'], s['height']


def read_gray(path, w=W, h=H):
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', path, '-frames:v', '1', '-vf', 'scale=%d:%d' % (w, h),
                          '-f', 'rawvideo', '-pix_fmt', 'gray', '-'], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(h, w).astype(np.float32) / 255.0


def read_rgb(path, w=W, h=H):
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', path, '-frames:v', '1', '-vf', 'scale=%d:%d' % (w, h),
                          '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(h, w, 3).astype(np.float32) / 255.0


def read_clip(path, fps=15, w=W, h=H, start=0.0, dur=None):
    cmd = ['ffmpeg', '-v', 'error']
    if start:
        cmd += ['-ss', str(start)]
    cmd += ['-i', path]
    if dur:
        cmd += ['-t', str(dur)]
    cmd += ['-vf', 'fps=%g,scale=%d:%d' % (fps, w, h), '-f', 'rawvideo', '-pix_fmt', 'gray', '-']
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    n = len(raw) // (w * h)
    return np.frombuffer(raw[:n * w * h], np.uint8).reshape(n, h, w).astype(np.float32) / 255.0


def read_frames(folder, w=W, h=H, every=1):
    """A folder of frames (jpg / tga / png, sorted by name) via one ffmpeg concat-free glob read."""
    files = sorted(f for f in glob.glob(os.path.join(folder, '*')) if f.lower().endswith(('.jpg', '.tga', '.png')))
    files = files[::every]
    if not files:
        return np.zeros((0, h, w), np.float32), []
    lst = os.path.join(folder, '_list.txt')
    with open(lst, 'w', encoding='utf-8') as f:
        for p in files:
            f.write("file '%s'\n" % p.replace('\\', '/').replace("'", r"'\''"))
    try:
        raw = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'concat', '-safe', '0', '-i', lst, '-vf',
                              'scale=%d:%d' % (w, h), '-f', 'rawvideo', '-pix_fmt', 'gray', '-'],
                             capture_output=True, check=True).stdout
    finally:
        os.remove(lst)
    n = len(raw) // (w * h)
    return np.frombuffer(raw[:n * w * h], np.uint8).reshape(n, h, w).astype(np.float32) / 255.0, files


def stretch(frames, gamma=0.5):
    """Levels for dark captures (the game's jpg frames under HDR output: dark ground, clipped sky): the clip's
    1st..99.5th percentile to 0..1, then a gamma lift, so changes in the shadows count like the rest."""
    sample = frames[::max(1, len(frames) // 20)]
    lo, hi = np.percentile(sample, 1), np.percentile(sample, 99.5)
    return np.clip((frames - lo) / max(1e-3, hi - lo), 0, 1) ** gamma


def write_png(arr, path):
    """arr: HxW (0..1) or HxWx3 (0..1) -> PNG."""
    a = np.clip(arr, 0, 1)
    if a.ndim == 2:
        a = np.repeat(a[..., None], 3, -1)
    h, w = a.shape[:2]
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', '%dx%d' % (w, h),
                    '-i', '-', path], input=(a * 255 + 0.5).astype(np.uint8).tobytes(), check=True)
    return path


def heat(v):
    """0..1 -> black-red-yellow-white."""
    v = np.clip(v, 0, 1)
    return np.stack([np.clip(v * 3, 0, 1), np.clip(v * 3 - 1, 0, 1), np.clip(v * 3 - 2, 0, 1)], -1)


def box_blur(a, r):
    """Separable box blur, radius r, edges clamped."""
    if r <= 0:
        return a
    k = 2 * r + 1
    p = np.pad(a, ((r, r), (r, r)), mode='edge')
    c = np.cumsum(np.cumsum(p, 0), 1)
    c = np.pad(c, ((1, 0), (1, 0)))
    return (c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]) / (k * k)


# ---------------------------------------------------------------- A1 horizon band

def longest_run(mask, gap=3):
    """Longest run of True in a 1-D mask, gaps up to `gap` bridged. Returns (length, start)."""
    best, start, cur, cur_start, miss = 0, 0, 0, 0, 0
    for i, v in enumerate(mask):
        if v:
            if cur == 0:
                cur_start = i
            cur += 1 + miss
            miss = 0
        elif cur:
            miss += 1
            if miss > gap:
                cur, miss = 0, 0
        if cur > best:
            best, start = cur, cur_start
    return best, start


def horizon(path, edge=0.03, flat=0.012):
    """A1: rows where a sharp, perfectly straight edge spans a long stretch of the width, with a flat (nearly
    textureless) band directly below it. Terrain and treelines are jagged; a cut-off plane is not."""
    rgb = read_rgb(path)
    g = rgb.mean(-1)
    gy = np.abs(g[1:] - g[:-1])  # row r = edge between r and r+1
    best = {'score': 0.0, 'row': None}
    for r in range(int(H * 0.08), int(H * 0.8)):
        m = gy[r - 1:r + 2].max(0) > edge  # the edge may spread over 2-3 rows after scaling
        run, x0 = longest_run(m, gap=4)
        if run < W * 0.08:
            continue
        x1 = x0 + run
        below = rgb[r + 3:r + 11, x0:x1]
        above = rgb[max(0, r - 9):r - 2, x0:x1]
        tex = float(np.abs(np.diff(below.mean(-1), axis=1)).mean())
        tex_above = float(np.abs(np.diff(above.mean(-1), axis=1)).mean()) if above.size else 1.0
        if tex > flat:
            continue
        # straight: per column the strongest edge within +-4 rows lies on one line (terrain wanders)
        win = gy[max(0, r - 4):r + 5, x0:x1]
        ys = win.argmax(0).astype(np.float64)
        xs = np.arange(x1 - x0, dtype=np.float64)
        k, c = np.polyfit(xs, ys, 1)
        resid = float(np.sqrt(np.mean((ys - (k * xs + c)) ** 2)))
        straight = float(np.clip(1.0 - (resid - 0.5) / 1.5, 0, 1)) * (1.0 if abs(k) < 0.03 else 0.3)
        contrast = float(win.max(0).mean())
        score = (run / W) * straight * min(1.0, contrast / 0.06)
        if score > best['score']:
            col_b = below.reshape(-1, 3).mean(0)
            best = {'score': round(score, 3), 'row': r, 'row_frac': round(r / H, 3), 'x0': x0, 'x1': x1,
                    'span': round(run / W, 3), 'straight': round(straight, 2), 'resid_px': round(resid, 2),
                    'slope': round(float(k), 4), 'contrast': round(contrast, 3), 'band_tex': round(tex, 4),
                    'above_tex': round(tex_above, 4), 'band_rgb': [round(float(v), 3) for v in col_b]}
    return best


def horizon_evidence(path, res, out):
    rgb = read_rgb(path)
    if res.get('row') is not None:
        r, x0, x1 = res['row'], res['x0'], res['x1']
        rgb = rgb.copy()
        rgb[max(0, r - 6):max(1, r - 4), x0:x1] = [1.0, 0.1, 0.8]  # marker just above: the edge stays visible
    return write_png(rgb, out)


# ---------------------------------------------------------------- A3 flicker

def flicker(path, fps=15, start=0.0, dur=None, top=6):
    """A3: still camera. Mean absolute frame-to-frame change per pixel after removing the global (exposure,
    cloud shadow) change; hot spots = small areas far above their surroundings that change all the time."""
    f = read_clip(path, fps, start=start, dur=dur)
    if len(f) < 4:
        return {'score': 0.0, 'frames': len(f), 'error': 'too few frames'}, None
    f = f - f.mean((1, 2), keepdims=True)
    d = np.abs(np.diff(f, axis=0))
    flick = d.mean(0)
    # alternation: flicker goes up and down, drift / motion goes one way for a while
    s = np.diff(f, axis=0)
    alt = (np.sign(s[1:]) != np.sign(s[:-1])) & (np.abs(s[1:]) > 2 / 255)
    altf = alt.mean(0)
    local = box_blur(flick, 12) + 1e-4
    ratio = flick / local
    hot = (ratio > 3) & (flick > 1.5 / 255) & (altf > 0.25)
    frac = float(hot.mean())
    spots = []
    h2 = hot.copy()
    for _ in range(top):
        if not h2.any():
            break
        v = np.where(h2, flick * altf, 0)
        y, x = np.unravel_index(int(v.argmax()), v.shape)
        spots.append({'x': int(x), 'y': int(y), 'change': round(float(flick[y, x] * 255), 2),
                      'alternation': round(float(altf[y, x]), 2)})
        h2[max(0, y - 16):y + 17, max(0, x - 16):x + 17] = False
    score = round(min(1.0, frac * 400) * (1 if spots else 0), 3)
    res = {'score': score, 'frames': int(len(f)), 'hot_frac': round(frac, 5),
           'median_change': round(float(np.median(flick) * 255), 2), 'spots': spots}
    return res, (flick, hot, f)


def flicker_evidence(path, res, maps, out):
    flick, hot, f = maps
    base = np.repeat((f[len(f) // 2] - f[len(f) // 2].min())[..., None], 3, -1)
    base = base / max(1e-6, base.max()) * 0.6
    hm = heat(flick / (8 / 255))  # fixed scale: quiet clips stay dark (PQ code values, 8 codes = full)
    img = np.where(hot[..., None], [0.2, 1.0, 1.0], base * 0.6 + hm * 0.6)
    for s in res['spots']:
        x, y = s['x'], s['y']
        img[max(0, y - 12):y + 13, max(0, x - 12)] = [0, 1, 0]
        img[max(0, y - 12):y + 13, min(W - 1, x + 12)] = [0, 1, 0]
        img[max(0, y - 12), max(0, x - 12):x + 13] = [0, 1, 0]
        img[min(H - 1, y + 12), max(0, x - 12):x + 13] = [0, 1, 0]
    return write_png(img, out)


# ---------------------------------------------------------------- A2 / A4 / A5 pops and snaps

def pops(frames, fps=60.0, tile=20):
    """frames: (N, H, W). Pops = a tile's frame difference far above its own recent level while most tiles
    stay calm; snaps = one-frame steps of the global mean far above the clip's usual mean change."""
    n = len(frames)
    if n < 8:
        return {'score': 0.0, 'frames': n, 'error': 'too few frames'}
    m = frames.mean((1, 2))
    dm = np.abs(np.diff(m))
    dm[:5] = 0  # the first captured frames of a render can be stale or black
    base = np.median(dm) + 1e-4
    snaps = [{'t': round((i + 1) / fps, 3), 'frame': int(i + 1), 'step': round(float(dm[i] * 255), 2),
              'x_median': round(float(dm[i] / base), 1)}
             for i in np.argsort(dm)[::-1][:5] if dm[i] > max(6 * base, 2.5 / 255)]
    th, tw = H // tile, W // tile
    t = frames[:, :th * tile, :tw * tile].reshape(n, th, tile, tw, tile)
    d = np.abs(np.diff(t, axis=0)).mean((2, 4))  # (n-1, th, tw)
    found = []
    k = 6
    for i in range(k, len(d) - k):
        ref = np.median(np.concatenate([d[i - k:i], d[i + 1:i + 1 + k]]), axis=0) + 1.5 / 255
        r = d[i] / ref
        spike = (r > 4) & (d[i] > 6 / 255)
        cnt = int(spike.sum())
        if 0 < cnt <= max(2, int(0.08 * th * tw)):
            ys, xs = np.nonzero(spike)
            found.append({'t': round((i + 1) / fps, 3), 'frame': int(i + 1), 'tiles': cnt,
                          'max_ratio': round(float(r[spike].max()), 1),
                          'box': [int(xs.min() * tile), int(ys.min() * tile), int((xs.max() + 1) * tile),
                                  int((ys.max() + 1) * tile)]})
    found.sort(key=lambda p: -p['max_ratio'])
    score = min(1.0, len(found) / 10.0) * 0.5 + (0.5 if snaps else 0.0)
    return {'score': round(score, 3), 'frames': n, 'pops': found[:12], 'pop_count': len(found), 'snaps': snaps,
            'mean_curve': [round(float(v * 255), 1) for v in m[::max(1, n // 60)]]}


def strip(frames, out, band=(0.15, 0.55), every=None, cols=8):
    """The upper image band (where far treelines and the horizon sit) at evenly spaced times, stacked: a fade-in
    shows as structure appearing from one row to the next."""
    n = len(frames)
    cols = min(cols, n)
    idx = np.linspace(0, n - 1, cols).astype(int) if every is None else np.arange(0, n, every)
    y0, y1 = int(H * band[0]), int(H * band[1])
    rows = [frames[i, y0:y1] for i in idx]
    img = np.concatenate(rows, 0)
    return write_png(img, out), [int(i) for i in idx]


def pair(frames, i, out, box=None):
    a, b = frames[max(0, i - 1)], frames[i]
    img = np.concatenate([a, np.abs(b - a) * 4, b], 1)
    img = np.repeat(img[..., None], 3, -1)
    if box:
        x0, y0, x1, y1 = box
        for off in (0, W, 2 * W):
            img[y0, off + x0:off + x1] = [1, 0, 0]
            img[min(H - 1, y1 - 1), off + x0:off + x1] = [1, 0, 0]
            img[y0:y1, off + x0] = [1, 0, 0]
            img[y0:y1, off + min(W - 1, x1 - 1)] = [1, 0, 0]
    return write_png(img, out)


def pops_evidence(frames, res, out_dir, name, fps):
    os.makedirs(out_dir, exist_ok=True)
    ev = {}
    ev['strip'], _ = strip(frames, os.path.join(out_dir, name + '_strip.png'))
    for j, p in enumerate(res.get('pops', [])[:3]):
        ev['pop%d' % j] = pair(frames, p['frame'], os.path.join(out_dir, '%s_pop%d.png' % (name, j)), p['box'])
    for j, s in enumerate(res.get('snaps', [])[:2]):
        ev['snap%d' % j] = pair(frames, s['frame'], os.path.join(out_dir, '%s_snap%d.png' % (name, j)))
    return ev


# ---------------------------------------------------------------- self-test

def selftest(out):
    os.makedirs(out, exist_ok=True)
    rng = np.random.default_rng(1)
    # A1: sky gradient, a flat ochre band from row 150 with a straight top edge, textured ground below
    img = np.zeros((H, W, 3), np.float32)
    img[:150] = np.linspace(0.45, 0.8, 150)[:, None, None] * np.array([0.6, 0.75, 1.0])
    img[150:175] = [0.62, 0.52, 0.36]
    img[175:] = 0.25 + 0.15 * rng.random((H - 175, W, 1))
    p = write_png(img, os.path.join(out, 'band.png'))
    hb = horizon(p)
    img2 = img.copy()
    rows = (150 + 8 * np.sin(np.arange(W) / 9.0)).astype(int)  # jagged edge: terrain, no band
    for x in range(W):
        img2[rows[x]:175, x] = 0.25 + 0.15 * rng.random((175 - rows[x], 3))
    p2 = write_png(img2, os.path.join(out, 'jagged.png'))
    hj = horizon(p2)
    # A3 / A2 / A5: 120 frames of a slowly panning texture, a flickering line, one pop and one snap
    base = rng.random((H, W * 2)).astype(np.float32)
    base = box_blur(base, 3)
    frames = np.stack([base[:, i:i + W] for i in range(0, 120)])
    still = np.repeat(base[None, :, :W], 60, 0).copy()
    still[::2, 200:203, 300:360] += 0.15  # flickering fence line
    still += rng.normal(0, 0.003, still.shape).astype(np.float32)
    clip = os.path.join(out, 'still.mkv')
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'gray', '-s', '%dx%d' % (W, H),
                    '-r', '15', '-i', '-', '-c:v', 'ffv1', clip],
                   input=(np.clip(still, 0, 1) * 255).astype(np.uint8).tobytes(), check=True)
    fl, _ = flicker(clip)
    frames[50, 100:120, 400:440] += 0.4  # one-frame pop
    frames[80:] += 0.08  # snap
    po = pops(frames)
    ok = (hb['score'] > 0.5 and abs(hb['row'] - 149) <= 1 and hj['score'] < 0.2 and fl['spots']
          and abs(fl['spots'][0]['y'] - 201) <= 3 and any(p['frame'] == 50 for p in po['pops'])
          and any(s['frame'] == 80 for s in po['snaps']))
    print(json.dumps({'band': hb, 'jagged': hj, 'flicker': fl, 'pops': {k: po[k] for k in ('pops', 'snaps')}},
                     indent=1))
    print('SELFTEST', 'ok' if ok else 'FAILED')
    return 0 if ok else 1


# ---------------------------------------------------------------- CLI

def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('cmd', choices=['horizon', 'flicker', 'pops', 'selftest'])
    ap.add_argument('inputs', nargs='*')
    ap.add_argument('--out', help='evidence folder (default: next to the input)')
    ap.add_argument('--fps', type=float, default=None)
    ap.add_argument('--start', type=float, default=0.0)
    ap.add_argument('--dur', type=float, default=None)
    a = ap.parse_args()
    if a.cmd == 'selftest':
        return selftest(a.out or os.path.join('captures', 'artifacts_selftest'))
    for p in a.inputs:
        out = a.out or os.path.dirname(os.path.abspath(p))
        os.makedirs(out, exist_ok=True)
        name = os.path.splitext(os.path.basename(p.rstrip('/\\')))[0]
        if a.cmd == 'horizon':
            r = horizon(p)
            r['evidence'] = horizon_evidence(p, r, os.path.join(out, name + '_a1.png'))
        elif a.cmd == 'flicker':
            r, maps = flicker(p, a.fps or 15, a.start, a.dur)
            if maps:
                r['evidence'] = flicker_evidence(p, r, maps, os.path.join(out, name + '_a3.png'))
        else:
            fps = a.fps or 60
            fr = read_frames(p)[0] if os.path.isdir(p) else read_clip(p, fps, start=a.start, dur=a.dur)
            fr = stretch(fr)
            r = pops(fr, fps)
            r['evidence'] = pops_evidence(fr, r, out, name, fps)
        r['input'] = p
        print(json.dumps(r), flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
