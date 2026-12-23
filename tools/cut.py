"""cut.py - edit list (TOML) -> finished video with ffmpeg: clips, transitions, titles, A/B wipes, audio.

Two timelines:
  sdr  BT.709, 8 bit, for review and SDR uploads
  pq   BT.2020 PQ (HDR10), 10 bit, with HDR10 metadata, for HDR uploads. SDR sources are mapped
       up with their white at `paper_white` nits; titles are drawn at paper white too. PQ sources pass through.
A PQ source in an sdr timeline is tone-mapped down (zscale + tonemap, white at `sdr_white` of the source).
Encoder (`--enc`, edit field `enc`): gpu = AV1 on an NVIDIA GPU (av1_nvenc, p7, constant quality `cq`), cpu =
H.264 (libx264, sdr) / HEVC (libx265, pq) at `crf`; auto (default) = gpu when av1_nvenc works, else cpu. Also for
the dedupe output. GPU guard: while KingdomCome.exe or obs64.exe runs (a capture may be going) nothing runs on the
GPU, no NVDEC decode, no NVENC encode, not even the av1_nvenc test (auto -> cpu, gpu -> refused); environment
MOODY_GPU=1 allows the GPU anyway, MOODY_GPU=0 keeps it off.

  cut.py build EDIT.toml [-o OUT] [--mode sdr|pq] [--enc E] [--keep]   segments (FFV1) -> joined -> encoded
  cut.py mix EDIT.toml VIDEO [-o OUT]                         audio only: the [[audio]] beds mixed, normalised
                                                              without changing the dynamics, muxed onto VIDEO
                                                              (video stream copied)
  cut.py check VIDEO                                         black / frozen stretches, repeated frames, loudness
  cut.py sheet VIDEO [--every 2] [-o SHEET.jpg]              one frame every N s, tiled (PQ is tone-mapped)
  cut.py thumb STILL --title T [--sub S] [-o thumb.jpg]      1280x720 thumbnail with a title
  cut.py dedupe CLIP [-o OUT] [--thr X] [--frames N]         OBS recording of a fixed-step render (the game
                                                              slower than OBS's 60 fps) -> every game frame once,
                                                              60 fps, colour (PQ) kept; N (render frame count,
                                                              default from the shot's json) caps and checks it;
                                                              writes OUT's .json too (plan, scores, repairs)

Edit list (paths relative to the TOML file):
  [output]   width, height, fps, mode ("sdr" | "pq"), font, paper_white (nits, 203), sdr_white (nits, 203),
             enc ("auto" | "gpu" | "cpu"), cq (gpu, 19), crf (cpu), audio_lufs (-14), audio_limit (limiter dBFS, -2), music (file, optional), music_gain (dB), music_fade (s)
  [[item]]   one of
             clip = "file"          in, out (s, source time), or dur
             ab = ["a", "b"]        same move twice (before / after): a moving vertical wipe, labels ab_labels
             card = true            black card, dur
             common: trans ("cut" | "dissolve" | "fade_black", into this item), trans_dur (s),
                     title, sub (centred title, fades), lower (lower third, first `lower_dur` s)
  [[audio]]  src, at (timeline s), in (source s), dur, gain (dB), fade (s, both ends) or fade_in / fade_out,
             curve (afade curve, "tri"), pan (-1 left .. 1 right); a source shorter than in + dur is looped;
             4-channel sources are folded to stereo

Standard library only; ffmpeg + ffprobe on PATH (zscale, xfade, maskedmerge, drawtext, loudnorm).
"""
import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tomllib

FONT_DEFAULT = 'C:/Windows/Fonts/constan.ttf'
MASTER_DISPLAY = 'G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1)'  # P3 D65 1000 nits
MAX_CLL = '1000,400'
_GPU = None
_GPU_NOTE = []


def gpu_off_reason():
    """Why the GPU (NVDEC / NVENC) must not be used now, or None. Suite rule: nothing on the GPU while the game
    or OBS runs (a capture may be going; a decode or encode on the GPU then costs the capture frames).
    MOODY_GPU=0 forces the GPU off, MOODY_GPU=1 allows it anyway."""
    env = os.environ.get('MOODY_GPU', '').strip()
    if env in ('0', '1'):
        return 'MOODY_GPU=0' if env == '0' else None
    try:
        out = subprocess.run(['tasklist', '/FO', 'CSV', '/NH'], capture_output=True, text=True,
                             errors='replace').stdout.lower()
    except OSError:  # no tasklist (not Windows): no game, no OBS here
        return None
    names = [x for x in ('kingdomcome.exe', 'obs64.exe') if '"%s"' % x in out]
    return ' / '.join(names) + ' running' if names else None


def gpu_busy():
    """True while the GPU must stay off (gpu_off_reason); says so once per run."""
    why = gpu_off_reason()
    if why and why not in _GPU_NOTE:
        _GPU_NOTE.append(why)
        print('GPU off: %s (software decode / encode; MOODY_GPU=1 overrides)' % why)
    return bool(why)


def hwdec():
    """Decoder arguments: NVDEC unless the GPU must stay off (gpu_busy)."""
    return [] if gpu_busy() else ['-hwaccel', 'cuda']


def gpu_ok():
    """True when ffmpeg can encode AV1 on an NVIDIA GPU (one-frame test, cached). False without a test while the
    game or OBS runs (gpu_busy): even the test encode would run on the GPU."""
    global _GPU
    if gpu_busy():
        return False
    if _GPU is None:
        _GPU = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=black:s=256x144:d=0.1',
                               '-frames:v', '1', '-c:v', 'av1_nvenc', '-f', 'null', '-'],
                              capture_output=True).returncode == 0
    return _GPU


def use_gpu(enc):
    if enc == 'cpu':
        return False
    if enc == 'gpu':
        why = gpu_off_reason()
        if why:
            raise SystemExit('--enc gpu refused: %s (MOODY_GPU=1 overrides): use --enc cpu' % why)
        if not gpu_ok():
            raise SystemExit('av1_nvenc does not work here (driver / GPU / ffmpeg build): use --enc cpu')
    return gpu_ok()


def video_enc(pq, gpu, cq=19, crf=None, hdr10=False):
    """Video encoder arguments. gpu: AV1 on NVENC at constant quality cq (lower = better); cpu: libx264 (SDR) /
    libx265 (PQ) at crf. hdr10: x265 writes the HDR10 SEI itself; for AV1 add_hdr10() puts it in afterwards."""
    pix = 'p010le' if pq else 'yuv420p'
    if gpu:
        v = ['-c:v', 'av1_nvenc', '-preset', 'p7', '-tune', 'hq', '-rc', 'vbr', '-cq', str(cq), '-b:v', '0',
             '-multipass', '2', '-spatial-aq', '1', '-temporal-aq', '1', '-rc-lookahead', '32', '-pix_fmt', pix]
    elif pq:
        x265 = 'colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc'
        if hdr10:
            x265 = 'hdr10=1:repeat-headers=1:%s:master-display=%s:max-cll=%s' % (x265, MASTER_DISPLAY, MAX_CLL)
        v = ['-c:v', 'libx265', '-preset', 'medium', '-crf', str(16 if crf is None else crf),
             '-pix_fmt', 'yuv420p10le', '-tag:v', 'hvc1', '-x265-params', x265]
    else:
        v = ['-c:v', 'libx264', '-preset', 'slow', '-crf', str(14 if crf is None else crf), '-profile:v', 'high',
             '-pix_fmt', 'yuv420p']
    tags = ['bt2020', 'smpte2084', 'bt2020nc'] if pq else ['bt709', 'bt709', 'bt709']
    return v + ['-color_primaries', tags[0], '-color_trc', tags[1], '-colorspace', tags[2]]


def tag_frames(pq):
    """Filter that tags the frames with their colour space. ffmpeg 8+ encoders take the colour description from
    the frames; untagged frames (a rawvideo pipe, some filter outputs) end up 'unknown' in the stream even with
    -color_trc / -color_primaries set (av1_nvenc; x265 wrote its own from x265-params)."""
    if pq:
        return 'setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc:range=tv'
    return 'setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv'


def add_hdr10(path):
    """Stream copy with the HDR10 static metadata (mastering display, MaxCLL / MaxFALL) on the video stream:
    ffmpeg takes them only as input options, so they go in with a remux after the encode."""
    tmp = path + '.tmp' + os.path.splitext(path)[1]
    run(['ffmpeg', '-v', 'error', '-y', '-mastering_display', MASTER_DISPLAY, '-content_light', MAX_CLL,
         '-i', path, '-map', '0', '-c', 'copy', '-movflags', '+faststart', tmp])
    os.replace(tmp, path)


def graph_file(graph, work, name):
    """['-/filter_complex', FILE] with the graph written to work/name: the Windows command line takes 32 767
    characters, the mix of the showcase edit was at ~25 k (64 beds) as arguments. `-/opt FILE` reads an option's
    value from a file (ffmpeg 7+; -filter_complex_script is gone in ffmpeg 9.1, checked 2026-12-08)."""
    p = os.path.join(work, name)
    with open(p, 'w', encoding='utf-8') as f:
        f.write(graph)
    return ['-/filter_complex', p]


def run(args, **kw):
    r = subprocess.run(args, **kw)
    if r.returncode:
        raise SystemExit('ffmpeg failed (%d): %s' % (r.returncode, ' '.join(str(a) for a in args)[:600]))
    return r


def probe(path):
    out = subprocess.run(['ffprobe', '-v', 'error', '-show_entries',
                          'stream=codec_type,width,height,r_frame_rate,color_transfer,pix_fmt:format=duration',
                          '-of', 'json', path], capture_output=True, text=True, check=True).stdout
    data = json.loads(out)
    v = next((s for s in data['streams'] if s['codec_type'] == 'video'), {})
    return {'w': v.get('width'), 'h': v.get('height'), 'pq': v.get('color_transfer') == 'smpte2084',
            'dur': float(data['format'].get('duration', 0)), 'audio': any(s['codec_type'] == 'audio'
                                                                         for s in data['streams'])}


def pq_code(nits):
    """ST 2084 inverse EOTF: nits -> signal 0..1."""
    m1, m2, c1, c2, c3 = 2610 / 16384, 2523 / 4096 * 128, 3424 / 4096, 2413 / 4096 * 32, 2392 / 4096 * 32
    y = (max(nits, 0) / 10000.0) ** m1
    return ((c1 + c2 * y) / (1 + c3 * y)) ** m2


def esc(text):
    return (text.replace('\\', '\\\\').replace(':', '\\:').replace("'", "\u2019").replace('%', '\\%')
            .replace(',', '\\,'))


def font_arg(font):
    return font.replace('\\', '/').replace(':', '\\:')


class Edit:
    def __init__(self, path, mode=None):
        with open(path, 'rb') as f:
            data = tomllib.load(f)
        self.base = os.path.dirname(os.path.abspath(path))
        o = data.get('output', {})
        self.w, self.h, self.fps = int(o.get('width', 2560)), int(o.get('height', 1440)), int(o.get('fps', 60))
        self.mode = mode or o.get('mode', 'sdr')
        self.font = o.get('font', FONT_DEFAULT)
        self.paper = float(o.get('paper_white', 203))
        self.sdr_white = float(o.get('sdr_white', 203))
        self.crf = int(o.get('crf', 14 if self.mode == 'sdr' else 16))
        self.cq = int(o.get('cq', 19))
        self.enc = o.get('enc', 'auto')
        self.lufs = float(o.get('audio_lufs', -14))
        # limiter level (linear); unset = 0.79 as before (about -2 dBFS), so older edits mix byte-identical
        self.limit = 10 ** (float(o['audio_limit']) / 20) if 'audio_limit' in o else 0.79
        self.music = self.path(o['music']) if o.get('music') else None
        self.music_gain, self.music_fade = float(o.get('music_gain', -3)), float(o.get('music_fade', 3))
        self.items = data.get('item', [])
        self.audio = data.get('audio', [])

    def path(self, p):
        return p if os.path.isabs(p) else os.path.join(self.base, p)

    # colour: text colour and the per-source conversion into the timeline
    def text_color(self):
        if self.mode == 'sdr':
            return 'white'
        v = round(pq_code(self.paper) * 255)
        return '0x%02x%02x%02x' % (v, v, v)

    def to_timeline(self, pq_src):
        """Filter chain that brings one source into the timeline's colour and format."""
        if self.mode == 'sdr':
            if not pq_src:
                return 'format=yuv420p'
            # PQ -> linear (1.0 = sdr_white nits) -> tone map -> BT.709
            return ('zscale=tin=smpte2084:min=bt2020nc:pin=bt2020:rin=tv:t=linear:npl=%g,format=gbrpf32le,'
                    'tonemap=mobius:param=0.3:desat=0,zscale=p=bt709:t=bt709:m=bt709:r=tv,format=yuv420p'
                    % self.sdr_white)
        if pq_src:
            return 'format=yuv420p10le'
        # SDR (BT.709 / sRGB-ish) -> linear (1.0 = paper white) -> BT.2020 PQ
        return ('zscale=tin=bt709:min=bt709:pin=bt709:rin=tv:t=linear:p=bt709:m=gbr:npl=%g,format=gbrpf32le,'
                'zscale=pin=bt709:tin=linear:min=gbr:p=bt2020:t=smpte2084:m=bt2020nc:r=tv:npl=%g,format=yuv420p10le'
                % (self.paper, self.paper))

    def pix(self):
        return 'yuv420p' if self.mode == 'sdr' else 'yuv420p10le'

    def norm(self, pq_src):
        # setpts from the frame number first: the dedupe clips are 60 fps in mkv with a 1 ms time base (16 / 17 ms
        # steps); fps= on those rounded timestamps repeated a frame and dropped the next now and then (2026-12-06:
        # two freezes in k_graves_rain in the cut, none in the clip itself)
        return ('setpts=N/FRAME_RATE/TB,fps=%d,scale=%d:%d:flags=lanczos,setsar=1,%s'
                % (self.fps, self.w, self.h, self.to_timeline(pq_src)))

    def texts(self, item, dur):
        """drawtext filters for title / sub / lower third with soft fades."""
        out, col, f = [], self.text_color(), font_arg(self.path(self.font) if not os.path.isabs(self.font)
                                                      else self.font)
        h = self.h

        def fade(a, b, fd=0.8):
            return ("alpha='if(lt(t,%.3f),0,if(lt(t,%.3f),(t-%.3f)/%.3f,if(lt(t,%.3f),1,"
                    "if(lt(t,%.3f),(%.3f-t)/%.3f,0))))'" % (a, a + fd, a, fd, b - fd, b, b, fd))
        if item.get('title'):
            a, b = float(item.get('title_at', 0.6)), float(item.get('title_end', dur - 0.4))
            y = '(h-text_h)/2' if not item.get('sub') else '(h/2)-text_h-%d' % (h // 90)
            out.append("drawtext=fontfile='%s':text='%s':fontsize=%d:fontcolor=%s:x=(w-text_w)/2:y=%s:%s:"
                       "shadowcolor=black@0.6:shadowx=2:shadowy=2" % (f, esc(item['title']), h // 11, col, y, fade(a, b)))
            if item.get('sub'):
                out.append("drawtext=fontfile='%s':text='%s':fontsize=%d:fontcolor=%s:x=(w-text_w)/2:y=(h/2)+%d:%s:"
                           "shadowcolor=black@0.6:shadowx=2:shadowy=2"
                           % (f, esc(item["sub"]), h // 24, col, h // 50, fade(a + 0.6, b)))
        if item.get('lower'):
            a = float(item.get('lower_at', 0.8))
            b = min(dur - 0.3, a + float(item.get('lower_dur', 4.0)))
            out.append("drawtext=fontfile='%s':text='%s':fontsize=%d:fontcolor=%s:x=w*0.06:y=h*0.84:%s:"
                       "shadowcolor=black@0.7:shadowx=2:shadowy=2" % (f, esc(item['lower']), h // 26, col, fade(a, b)))
        return out

    def ab_labels(self, item):
        f = font_arg(self.font)
        la, lb = item.get('ab_labels', ['Vanilla', 'MoodySuite'])
        col, s = self.text_color(), self.h // 32
        return ["drawtext=fontfile='%s':text='%s':fontsize=%d:fontcolor=%s:x=w*0.03:y=h*0.04:"
                "shadowcolor=black@0.7:shadowx=2:shadowy=2" % (f, esc(la), s, col),
                "drawtext=fontfile='%s':text='%s':fontsize=%d:fontcolor=%s:x=w*0.97-text_w:y=h*0.04:"
                "shadowcolor=black@0.7:shadowx=2:shadowy=2" % (f, esc(lb), s, col)]


def seg_encode(edit):
    return ['-an', '-c:v', 'ffv1', '-level', '3', '-slices', '16', '-g', '1', '-pix_fmt', edit.pix()]


def item_dur(edit, item):
    if item.get('card'):
        return float(item.get('dur', 4))
    if 'dur' in item:
        return float(item['dur'])
    src = item['clip'] if 'clip' in item else item['ab'][0]
    end = float(item.get('out', probe(edit.path(src))['dur']))
    return end - float(item.get('in', 0))


def build_segment(edit, i, item, dst):
    dur = item_dur(edit, item)
    t_in = float(item.get('in', 0))
    texts = edit.texts(item, dur)
    if item.get('card'):
        src = ['-f', 'lavfi', '-i', 'color=c=black:s=%dx%d:r=%d:d=%.3f' % (edit.w, edit.h, edit.fps, dur)]
        chain = ','.join(['format=%s' % edit.pix()] + texts)
        run(['ffmpeg', '-v', 'error', '-y'] + src + ['-vf', chain, '-t', '%.3f' % dur] + seg_encode(edit) + [dst])
        return dur
    if 'clip' in item:
        p = edit.path(item['clip'])
        chain = ','.join([edit.norm(probe(p)['pq'])] + texts)
        run(['ffmpeg', '-v', 'error', '-y', '-ss', '%.3f' % t_in, '-t', '%.3f' % dur, '-i', p, '-vf', chain,
             '-frames:v', str(round(dur * edit.fps))] + seg_encode(edit) + [dst])
        return dur
    # A/B: a soft-edged vertical wipe that travels from 85 % to 15 % and back across the item, divider line
    # at paper white like the titles (full white is 10 000 nits in PQ)
    a, b = edit.path(item['ab'][0]), edit.path(item['ab'][1])
    rgb = 'gbrp' if edit.mode == 'sdr' else 'gbrp10le'
    x = "W*(0.5+0.35*cos(2*PI*t/%.3f))" % dur
    fc = ('[0:v]%s,format=%s[a];[1:v]%s,format=%s[b];'
          'color=c=black:s=%dx%d:r=%d:d=%.3f,format=%s[m0];color=c=white:s=%dx%d:r=%d:d=%.3f,format=%s[m1];'
          '[m0][m1]overlay=x=\'%s\':y=0:eval=frame[m];[a][b][m]maskedmerge[ab];'
          'color=c=%s:s=4x%d:r=%d:d=%.3f,format=%s[line];[ab][line]overlay=x=\'%s-2\':y=0:eval=frame,'
          'format=%s%s[v]'
          % (edit.norm(probe(a)['pq']), rgb, edit.norm(probe(b)['pq']), rgb,
             edit.w, edit.h, edit.fps, dur, rgb, edit.w, edit.h, edit.fps, dur, rgb, x,
             edit.text_color(), edit.h, edit.fps, dur, rgb, x, edit.pix(),
             ''.join(',' + t for t in edit.ab_labels(item) + texts)))
    run(['ffmpeg', '-v', 'error', '-y', '-ss', '%.3f' % t_in, '-t', '%.3f' % dur, '-i', a,
         '-ss', '%.3f' % t_in, '-t', '%.3f' % dur, '-i', b, '-filter_complex', fc, '-map', '[v]',
         '-frames:v', str(round(dur * edit.fps))] + seg_encode(edit) + [dst])
    return dur


_src_dur = {}


def src_info(path):
    """(duration s, channels) of an audio source."""
    if path not in _src_dur:
        if not os.path.isfile(path):
            raise SystemExit('audio: no such file: %s' % path)
        out = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'a:0', '-show_entries',
                              'stream=channels:format=duration', '-of', 'json', path],
                             capture_output=True, text=True).stdout
        d = json.loads(out)
        _src_dur[path] = (float(d['format'].get('duration', 0)), int(d['streams'][0].get('channels', 2)))
    return _src_dur[path]


def audio_graph(edit, total, first_input, norm=True):
    """Inputs + filter for the audio beds (and music): one stereo track of `total` s, loudness-normalised
    (norm: single-pass loudnorm, which also evens out the dynamics; `mix` normalises with a fixed gain instead)."""
    ins, parts, n = [], [], first_input
    for a in edit.audio:
        src = edit.path(a['src'])
        dur = float(a.get('dur', 10))
        fade = float(a.get('fade', 1.5))
        f_in, f_out = float(a.get('fade_in', fade)), float(a.get('fade_out', fade))
        t_in = float(a.get('in', 0))
        sdur, chans = src_info(src)
        loop = ['-stream_loop', '-1'] if t_in + dur > sdur + 0.01 else []
        ins += loop + ['-ss', '%.3f' % t_in, '-t', '%.3f' % dur, '-i', src]
        at = int(round(float(a.get('at', 0)) * 1000))
        curve = a.get('curve', 'tri')
        pan = float(a.get('pan', 0))
        # 4-channel field recordings (FL FR RL RR): front + rear per side
        fold = 'pan=stereo|FL<0.6*c0+0.4*c2|FR<0.6*c1+0.4*c3,' if chans == 4 else ''
        bal = (',pan=stereo|FL=%.3f*FL|FR=%.3f*FR' % (min(1, 1 - pan), min(1, 1 + pan))) if pan else ''
        parts.append('[%d:a]%saformat=sample_rates=48000:channel_layouts=stereo%s,afade=t=in:d=%.2f:curve=%s,'
                     'afade=t=out:st=%.3f:d=%.2f:curve=%s,volume=%gdB,adelay=%d|%d[a%d]'
                     % (n, fold, bal, max(f_in, 0.01), curve, max(0, dur - f_out), max(f_out, 0.01), curve,
                        float(a.get('gain', 0)), at, at, n))
        n += 1
    if edit.music:
        ins += ['-i', edit.music]
        parts.append('[%d:a]aformat=sample_rates=48000:channel_layouts=stereo,atrim=0:%.3f,afade=t=in:d=%.2f,'
                     'afade=t=out:st=%.3f:d=%.2f,volume=%gdB[a%d]'
                     % (n, total, edit.music_fade, max(0, total - edit.music_fade), edit.music_fade,
                        edit.music_gain, n))
        n += 1
    ins += ['-f', 'lavfi', '-t', '%.3f' % total, '-i', 'anullsrc=r=48000:cl=stereo']
    labels = ''.join('[a%d]' % k for k in range(first_input, n)) + '[%d:a]' % n
    count = n - first_input + 1
    tail = ',loudnorm=I=%g:TP=-1:LRA=11' % edit.lufs if norm else ''
    fc = ';'.join(parts + ['%samix=inputs=%d:duration=longest:normalize=0,atrim=0:%.3f%s[aout]'
                           % (labels, count, total, tail)])
    return ins, fc, count > 1


def loudness(path):
    """(integrated LUFS, true peak dBTP) of an audio file (ebur128)."""
    r = subprocess.run(['ffmpeg', '-hide_banner', '-nostats', '-i', path, '-af', 'ebur128=peak=true', '-f', 'null', '-'],
                       capture_output=True, text=True)
    summary = r.stderr[r.stderr.rfind('Summary:'):]
    i = float(re.search(r'I:\s+(-?[\d.]+|-inf) LUFS', summary).group(1))
    tp = re.search(r'Peak:\s+(-?[\d.]+|-inf) dBFS', summary)
    return i, float(tp.group(1)) if tp else 0.0


def mix(path, video, out=None):
    """Mix the [[audio]] beds of an edit list and put them under an existing cut (video stream copied).
    Loudness: one fixed gain to `audio_lufs` + a limiter at `audio_limit` dBFS (default -2; AAC overshoots ~1-1.7 dB),
    so quiet shots stay quiet next to the downpour."""
    edit = Edit(path, None)
    total = probe(video)['dur']
    work = os.path.join(edit.base, '_mix_' + os.path.splitext(os.path.basename(path))[0])
    os.makedirs(work, exist_ok=True)
    raw = os.path.join(work, 'mix_raw.wav')
    ins, fc, has_audio = audio_graph(edit, total, 0, norm=False)
    if not has_audio:
        raise SystemExit('mix: the edit list has no [[audio]] beds')
    run(['ffmpeg', '-v', 'error', '-y'] + ins + graph_file(fc, work, 'mix_graph.txt') +
        ['-map', '[aout]', '-c:a', 'pcm_f32le', raw])
    i, tp = loudness(raw)
    gain = edit.lufs - i
    print('mix: %d beds, raw %.1f LUFS / %.1f dBTP -> gain %+.1f dB to %g LUFS'
          % (len(edit.audio), i, tp, gain, edit.lufs))
    out = out or os.path.splitext(video)[0] + '_sound.mp4'
    pq = probe(video)['pq']
    vin = (['-mastering_display', MASTER_DISPLAY, '-content_light', MAX_CLL] if pq else []) + ['-i', video]
    run(['ffmpeg', '-v', 'error', '-y'] + vin + ['-i', raw, '-map', '0:v', '-map', '1:a', '-c:v', 'copy',
         '-af', 'volume=%.2fdB,alimiter=limit=%.4f:level=false:attack=2:release=80' % (gain, edit.limit),
         '-c:a', 'aac', '-b:a', '320k', '-movflags', '+faststart', out])
    fi, ftp = loudness(out)
    print('%s  %.1f s  audio %.1f LUFS, %.1f dBTP' % (out, total, fi, ftp))
    shutil.rmtree(work)
    return out


def build(path, out=None, mode=None, keep=False, enc=None):
    edit = Edit(path, mode)
    work = os.path.join(edit.base, '_cut_' + os.path.splitext(os.path.basename(path))[0])
    os.makedirs(work, exist_ok=True)
    segs = []
    for i, item in enumerate(edit.items):
        dst = os.path.join(work, 'seg%03d.mkv' % i)
        dur = build_segment(edit, i, item, dst)
        kind = 'card' if item.get('card') else 'ab' if 'ab' in item else 'clip'
        print('segment %02d %-4s %5.2f s  %s' % (i, kind, dur, item.get('clip') or item.get('title') or
                                                  item.get('lower') or ' / '.join(item.get('ab', []))))
        segs.append((dst, dur, item.get('trans', 'cut'), float(item.get('trans_dur', 1.0))))
    # join: xfade chain (a cut is a one-frame xfade)
    ins, fc, prev, total = [], [], '[s0]', segs[0][1]
    for k, (p, d, _t, _td) in enumerate(segs):
        ins += ['-i', p]
        # exact timestamps from the frame number: the FFV1 segments are mkv with a 1 ms time base (16 / 17 ms
        # steps), and the output's -r repeated a frame now and then (2026-12-06: pure freezes in the tour cut at
        # 90.3, 111.2 and 111.6 s that no clip has)
        fc.append('[%d:v]setpts=N/%d/TB[s%d]' % (k, edit.fps, k))
    for k in range(1, len(segs)):
        _, d, trans, td = segs[k]
        if trans == 'cut':
            # two frames, not one: with one the offset lands on the last frame of the stream so far and float
            # rounding can put it behind it; xfade then never starts and the video ends there while the audio
            # runs on (2026-12-05: the tour stopped at 98.98 s of 183.8 s, at the 13th segment)
            td, tr = 2.0 / edit.fps, 'fade'
        else:
            tr = {'dissolve': 'fade', 'fade_black': 'fadeblack'}.get(trans, trans)
        off = total - td
        fc.append('%s[s%d]xfade=transition=%s:duration=%.4f:offset=%.4f[x%d]' % (prev, k, tr, td, off, k))
        prev = '[x%d]' % k
        total += d - td
    fc.append('%s%s[vout]' % (prev, tag_frames(edit.mode == 'pq')))
    vlabel = '[vout]'
    a_ins, a_fc, has_audio = audio_graph(edit, total, len(segs))
    graph = ';'.join(fc + [a_fc])
    out = out or os.path.join(edit.base, os.path.splitext(os.path.basename(path))[0] + '_%s.mp4' % edit.mode)
    pq, gpu = edit.mode == 'pq', use_gpu(enc or edit.enc)
    venc = video_enc(pq, gpu, edit.cq, edit.crf, hdr10=True)
    run(['ffmpeg', '-v', 'error', '-y'] + ins + a_ins + graph_file(graph, work, 'join_graph.txt') +
        ['-map', vlabel, '-map', '[aout]'] + venc +
        ['-r', str(edit.fps), '-c:a', 'aac', '-b:a', '320k', '-movflags', '+faststart', out])
    if pq and gpu:
        add_hdr10(out)
    vdur = float(subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v', '-show_entries', 'stream=duration',
                                 '-of', 'csv=p=0', out], capture_output=True, text=True).stdout.strip() or 0)
    if vdur < total - 0.1:
        raise SystemExit('build: the video stream is %.2f s of %.2f s (a transition broke the chain)' % (vdur, total))
    if not keep:
        shutil.rmtree(work)
    print('%s  %.1f s  %s  %s%s' % (out, total, edit.mode, 'AV1 (GPU)' if gpu else 'x264/x265 (CPU)',
                                    '' if has_audio else '  (silent: no audio beds)'))
    return out


# ---------------------------------------------------------------- checks

def check(path):
    info = probe(path)
    r = subprocess.run(['ffmpeg', '-v', 'info', '-i', path, '-vf',
                        'blackdetect=d=0.4:pix_th=0.05,freezedetect=n=0.0005:d=1.5,mpdecimate=hi=64*4:lo=64*2:frac=0.1',
                        '-af', 'ebur128=peak=true', '-f', 'null', '-'], capture_output=True, text=True)
    log = r.stderr
    lines = [ln for ln in log.splitlines() if 'black_start' in ln or 'freeze_start' in ln or 'freeze_duration' in ln]
    frames = [ln for ln in log.splitlines() if ln.startswith('frame=')]
    summary = log[log.rfind('Summary:'):] if 'Summary:' in log else ''
    print('%s: %.2f s, %sx%s, %s' % (path, info['dur'], info['w'], info['h'], 'PQ' if info['pq'] else 'SDR'))
    print('black / frozen stretches: %d' % len(lines))
    for ln in lines[:20]:
        print('  ' + ln.split(']')[-1].strip())
    kept = frames[-1].split('frame=')[1].split()[0] if frames else '?'
    print('frames after mpdecimate (near-repeats dropped): %s of %d' % (kept, round(info['dur'] * 60)))
    for ln in summary.splitlines():
        if 'I:' in ln or 'Peak:' in ln or 'LRA:' in ln:
            print('  loudness ' + ln.strip())


def sheet(path, every=2.0, out=None, width=480, cols=6):
    info = probe(path)
    tm = ('zscale=tin=smpte2084:min=bt2020nc:pin=bt2020:rin=tv:t=linear:npl=203,format=gbrpf32le,'
          'tonemap=mobius:param=0.3,zscale=p=bt709:t=bt709:m=bt709:r=tv,format=yuv420p,') if info['pq'] else ''
    n = max(1, int(info['dur'] // every))
    rows = math.ceil(n / cols)
    out = out or os.path.splitext(path)[0] + '_sheet.jpg'
    run(['ffmpeg', '-v', 'error', '-y', '-i', path, '-vf',
         "%sfps=1/%g,scale=%d:-1,drawtext=fontfile='%s':text='%%{pts\\:hms}':x=8:y=8:fontsize=18:fontcolor=white:"
         "box=1:boxcolor=black@0.5,tile=%dx%d" % (tm, every, width, font_arg('C:/Windows/Fonts/arial.ttf'), cols, rows),
         '-frames:v', '1', '-q:v', '3', out])
    print(out)
    return out


def thumb(still, title, sub=None, out=None, font=FONT_DEFAULT):
    out = out or os.path.splitext(still)[0] + '_thumb.jpg'
    f = font_arg(font)
    vf = ("scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,"
          "drawbox=y=ih*0.62:w=iw:h=ih*0.38:color=black@0.35:t=fill,"
          "drawtext=fontfile='%s':text='%s':fontsize=118:fontcolor=white:x=(w-text_w)/2:y=h*0.66:"
          "shadowcolor=black@0.8:shadowx=4:shadowy=4" % (f, esc(title)))
    if sub:
        vf += (",drawtext=fontfile='%s':text='%s':fontsize=44:fontcolor=white:x=(w-text_w)/2:y=h*0.86:"
               "shadowcolor=black@0.8:shadowx=3:shadowy=3" % (f, esc(sub)))
    run(['ffmpeg', '-v', 'error', '-y', '-i', still, '-vf', vf, '-frames:v', '1', '-q:v', '2', out])
    print(out, '%d KB' % (os.path.getsize(out) // 1024))
    return out


# ---------------------------------------------------------------- dedupe (HDR capture path)

# decode the OBS copies on the GPU (NVDEC; ffmpeg falls back to software when there is none): software AV1
# decoding of the 1440p copies held the CPU at 100 % with the GPU at 6 % (2026-12-05, six dedupes at once).
# hwdec() (top of the file): software decode while the game or OBS runs.


def render_frames(path):
    """Frame count of the fixed-step render an OBS copy belongs to: showcase.py writes NN_<shot>_<pass>.json
    (key `frames`) next to NN_<shot>_<pass>_obs.mp4."""
    base = os.path.splitext(path)[0]
    meta = (base[:-4] if base.endswith('_obs') else base) + '.json'
    try:
        with open(meta, encoding='utf-8') as f:
            return int(json.load(f).get('frames') or 0) or None
    except (OSError, ValueError):
        return None


def _luma(path, w=320, h=180):
    """320x180 luma of every frame and the mean absolute difference of each frame to the next (per mille)."""
    import numpy as np
    raw = subprocess.run(['ffmpeg', '-v', 'error'] + hwdec() + ['-i', path, '-an', '-vf',
                          'scale=%d:%d:flags=area,format=gray16le' % (w, h), '-f', 'rawvideo', '-'],
                         capture_output=True, check=True).stdout
    a = np.frombuffer(raw, np.uint16).reshape(-1, h, w)
    # in blocks: a float copy of a whole 2-minute copy is 1.6 GB, several dedupes at once ran out of memory
    d = np.concatenate([np.abs(np.diff(a[i:i + 257].astype(np.float32) / 65535, axis=0)).mean(axis=(1, 2)) * 1000
                        for i in range(0, len(a) - 1, 256)])
    return a, d


def _window_stat(x, k, fn):
    from numpy.lib.stride_tricks import sliding_window_view
    import numpy as np
    return fn(sliding_window_view(np.pad(x, k, mode='edge'), 2 * k + 1), axis=1)


def _keep_by_steps(d, n, start, gmin=2):
    """Exactly n game frames from start on: the n - 1 frame changes with the best summed score, at least gmin OBS
    frames apart (dynamic programming). Score of a change = log of its difference over the local level: the
    larger of the encoder noise (median of +-12 frames) and 0.35x the local step size (90th percentile of +-24):
    a noise bump between two big steps scores nothing, a faint step among faint steps scores well. Returns the
    OBS frame in the middle of each game frame's run."""
    import numpy as np
    N = len(d) + 1
    level = np.maximum(_window_stat(d, 12, np.median), 0.35 * _window_stat(d, 24, lambda v, axis: np.percentile(v, 90, axis=axis)))
    s = np.full(N, -1e9, np.float32)
    s[1:] = np.log(np.maximum(d / np.maximum(level, 1e-4), 1e-3))  # a change into frame b
    s[:start + 1] = -1e9
    prev = np.full(N, -1e9, np.float32)
    prev[start] = 0
    back = np.zeros((n, N), np.int32)
    idx = np.arange(N)
    for k in range(1, n):
        pm = np.maximum.accumulate(prev)
        am = np.maximum.accumulate(np.where(prev >= pm, idx, 0))  # where the running best sits
        cur = np.full(N, -1e9, np.float32)
        cur[gmin:] = pm[:-gmin] + s[gmin:]
        back[k, gmin:] = am[:-gmin]
        prev = cur
    b = int(np.argmax(prev))
    bounds = [b]
    for k in range(n - 1, 0, -1):
        b = int(back[k, b])
        bounds.append(b)
    bounds = bounds[::-1]
    ends = bounds[1:] + [min(N, bounds[-1] + int(np.median(np.diff(bounds))) if n > 1 else N)]
    return [(a_ + e_ - 1) // 2 for a_, e_ in zip(bounds, ends)]


# ---- copies that show an in-between image after every game frame (2026-12-08, night-7 OBS copies)
# The OBS copy of a slow render shows two images per game frame, strictly alternating: the game frame, then an
# image close to the mean of it and the next game frame (k_pond_drizzle: in a 12 s window 63 + 63 images; distance
# to the mean of its neighbours 0.64 per mille against 2.23 between them). Both kinds of change are equally large
# on the 320x180 luma, so the steps DP picks n of 2n equal changes at random and writes a mixed image in about every
# second frame; the even plans slide between both kinds in blocks and the rain pulses (FINDINGS 34).

def _images(d, gmin=2):
    """Every image change of an OBS copy, their number not known: the changes with a positive score (the same
    score as _keep_by_steps), at least gmin OBS frames apart, best sum. -> first OBS frame of each image."""
    import numpy as np
    N = len(d) + 1
    level = np.maximum(_window_stat(d, 12, np.median),
                       0.35 * _window_stat(d, 24, lambda v, axis: np.percentile(v, 90, axis=axis)))
    s = np.zeros(N, np.float32)
    s[1:] = np.log(np.maximum(d / np.maximum(level, 1e-4), 1e-3))
    best, take = np.zeros(N, np.float32), np.zeros(N, bool)
    for b in range(1, N):
        tk = (best[b - gmin] if b >= gmin else 0) + s[b]
        if s[b] > 0 and tk > best[b - 1]:
            best[b], take[b] = tk, True
        else:
            best[b] = best[b - 1]
    out, b = [], N - 1
    while b > 0:
        if take[b]:
            out.append(b)
            b -= gmin
        else:
            b -= 1
    return out[::-1]


def _inbetween(a, reps):
    """In-between-ness of each image: |image - mean of its neighbours| over half the neighbours' distance (320x180
    luma). ~0.5 for an image that is a mix of the game frames around it, ~1.5 for a game frame between two such
    mixes (2026-12-08, k_pond_drizzle night 7: 0.53 +- 0.10 / 1.55 +- 0.11). NaN at both ends."""
    import numpy as np
    m = np.full(len(reps), np.nan, np.float32)
    if len(reps) < 3:
        return m
    x0, x1 = a[reps[0]].astype(np.float32), a[reps[1]].astype(np.float32)
    for k in range(1, len(reps) - 1):
        x2 = a[reps[k + 1]].astype(np.float32)
        m[k] = np.abs(x1 - (x0 + x2) / 2).mean() / max(float(np.abs(x0 - x2).mean()) / 2, 1e-6)
        x0, x1 = x1, x2
    return m


REAL_PEN = {1: 2.5, 2: 0.0, 3: 0.6, 4: 2.5}  # Fable review: 1/4 cheap -> frames skipped after a cut + doubled   # images from pick to pick; 2 = game frame + its in-between image
REAL_ALT, REAL_SEP = 0.8, 1.6                 # the copy alternates: share of maxima 2 apart, m ratio real / rest


def _keep_real(a, d, n, start):
    """The n game frames of a copy that shows an in-between image after every game frame: exactly n images from
    start on, best sum of log(in-between-ness) minus a penalty for spacings other than 2 images (dynamic
    programming). -> (OBS frames or None, info). None when the copy does not alternate (one image per game frame:
    the steps plan is right there); info holds the numbers for the log and the sidecar, and `real_frames`, a mask
    of the OBS frames that belong to game-frame images (for _fill_freezes)."""
    import numpy as np
    b = _images(d)
    reps = [(s_ + e_ - 1) // 2 for s_, e_ in zip(b, b[1:] + [len(a)])]
    M = len(reps)
    i0 = next((i for i in range(M) if b[i] >= start), M)
    info = {'images': M, 'images_after_start': M - i0}
    if not 1.6 * n <= M - i0 <= 2.6 * n:
        info['why'] = 'no: %d images after the start for %d frames' % (M - i0, n)
        return None, info
    m = _inbetween(a, reps)
    # alternation over the render span only (the free-running head and tail show other images)
    end = min(M - 2, i0 + 2 * n + 2)
    hi = [k for k in range(max(2, i0), end) if m[k] > (m[k - 1] + m[k + 1]) / 2]
    hs = set(hi)
    rest = np.array([m[k] for k in range(max(2, i0), end) if k not in hs], np.float32)
    alt = float(np.mean(np.diff(hi) == 2)) if len(hi) > 10 else 0.0
    m_hi = float(np.nanmedian(m[hi])) if hi else 0.0
    m_lo = float(np.nanmedian(rest)) if len(rest) else 0.0
    sep = m_hi / max(m_lo, 1e-6)
    info.update(alternation=round(alt, 3), m_real=round(m_hi, 3), m_inbetween=round(m_lo, 3), m_ratio=round(sep, 2))
    if alt < REAL_ALT or sep < REAL_SEP:
        info['why'] = 'no alternation (share %.2f, m %.2f / %.2f = %.2f)' % (alt, m_hi, m_lo, sep)
        return None, info
    w = np.log(np.clip(np.nan_to_num(m, nan=1.0), 0.2, 3.0)).astype(np.float32)
    f = np.full(M, -1e9, np.float32)
    for j in range(4):
        if i0 + j < M:
            f[i0 + j] = w[i0 + j] - 0.3 * j
    back = np.zeros((n, M), np.int8)
    for k in range(1, n):
        best, arg = np.full(M, -1e9, np.float32), np.zeros(M, np.int8)
        for g, p in REAL_PEN.items():
            c = np.full(M, -1e9, np.float32)
            c[g:] = f[:-g] - p
            up = c > best
            best[up], arg[up] = c[up], g
        f = best + w
        back[k] = arg
    i = int(np.argmax(f))
    if f[i] < -1e8:
        info['why'] = 'no: fewer than %d images after the start' % n
        return None, info
    sel = [i]
    for k in range(n - 1, 0, -1):
        i -= int(back[k, i])
        sel.append(i)
    sel = sel[::-1]
    sp = np.diff(sel)
    ms = m[sel]
    real = np.zeros(len(a), bool)
    for k in hs | set(sel):
        real[b[k]:(b[k + 1] if k + 1 < M else len(a))] = True
    info.update(spacing2=int((sp == 2).sum()), spacings=len(sp), picks_m_mean=round(float(np.nanmean(ms)), 3),
                # picks that are not a local m maximum (an in-between image); m < 0.8 alone also counts the
                # real frames of a settling exposure after a cut (Fable review)
                picks_low_m=int(sum(1 for k in sel if 0 < k < M - 1 and m[k] <= (m[k - 1] + m[k + 1]) / 2)),
                first_image=sel[0], last_image=sel[-1], real_frames=real)
    info['why'] = ('yes: %d images, alternation %.2f, m %.2f / %.2f = %.2f, spacing 2 in %d of %d, picks with '
                   'm < 0.8: %d' % (M, alt, m_hi, m_lo, sep, info['spacing2'], len(sp), info['picks_low_m']))
    return [reps[i] for i in sel], info


def _stale(a, keep, lags=range(2, 21)):
    """Picked frames that show an older game frame again: the game now and then puts a frame of 4-8 steps ago on
    screen for one step (2026-12-05: ~2 % of the Kuttenberg tour frames, nearly always 6 back; a jump back and
    forth that no frame difference can tell from two steps). Such a frame matches the pick `lag` steps back to
    the encoder noise, far closer than its neighbours. 2026-12-06: lags 2-20 (the user still saw stutters)."""
    import numpy as np
    x = a[keep]

    def dist(i, j):
        return float(np.abs(x[i].astype(np.float32) - x[j]).mean())
    out = []
    for j in range(1, len(x) - 1):
        near = min(dist(j, j - 1), dist(j, j + 1))
        back = min((dist(j, j - L) for L in lags if j - L >= 0), default=near)
        if back < 0.35 * near:
            out.append(j)
    return out


def _seq(a, plan):
    """320x180 luma (float, per mille scale) of the frames a plan writes; mixes are mixed here too."""
    import numpy as np
    out = []
    for e in plan:
        if len(e) == 1:
            out.append(a[e[0]].astype(np.float32))
        else:
            out.append(a[e[0]].astype(np.float32) * (1 - e[2]) + a[e[1]].astype(np.float32) * e[2])
    return out


def _steps(seq):
    import numpy as np
    return np.array([float(np.abs(seq[j] - seq[j - 1]).mean()) / 65535 * 1000 for j in range(1, len(seq))])


def _irregular(a, plan):
    """Steps of the written frames outside 0.35-1.8x the median of +-7 steps (still stretches skipped): the
    smoothness score of a plan, lower is better (the same measure as FINDINGS section 26 of the tour)."""
    import numpy as np
    d = _steps(_seq(a, plan))
    if len(d) < 16:
        return 0
    med = _window_stat(d, 7, np.median)
    r = d / np.maximum(med, 1e-6)
    return int(((med > 0.15) & ((r < 0.35) | (r > 1.8))).sum())


def _otsu(d):
    """Split of the OBS frame differences into repeats and game frame changes: Otsu on log10."""
    import numpy as np
    # bit-identical repeats (d ~ 0, the encoder copied the frame) would form a third cluster and pull the
    # split below the noisy repeats: they are repeats anyway, leave them out of the search
    x = np.log10(d[d > 1e-3] + 1e-4)
    hist, edges = np.histogram(x, bins=64)
    mids = (edges[:-1] + edges[1:]) / 2
    best, thr_l = -1, mids[0]
    for k in range(1, 64):
        w0, w1 = hist[:k].sum(), hist[k:].sum()
        if not w0 or not w1:
            continue
        m0, m1 = (hist[:k] * mids[:k]).sum() / w0, (hist[k:] * mids[k:]).sum() / w1
        v = w0 * w1 * (m0 - m1) ** 2
        if v > best:
            best, thr_l = v, mids[k]
    return 10 ** thr_l


def _repair_freezes(a, plan):
    """A freeze (a written frame equal to the one before, < 0.25x the local step) next to a double step is a game
    frame picked twice and its neighbour lost: replace the frozen frame by a mix of the frames around it, so the
    motion takes two half steps instead of a stop and a jump (2026-12-06: k_graves_rain, k_pond_drizzle)."""
    import numpy as np
    plan = list(plan)
    d = _steps(_seq(a, plan))
    if len(d) < 16:
        return plan, 0
    med = _window_stat(d, 7, np.median)
    fixed = 0
    for j in range(1, len(d) - 1):   # d[j] = step from frame j to frame j + 1
        if med[j] <= 0.15 or d[j] >= 0.25 * med[j]:
            continue
        p = j + 1                   # frame p repeats frame j
        if d[j + 1] > 1.4 * med[j] and p + 1 < len(plan) and len(plan[j]) == 1 and len(plan[p + 1]) == 1:
            plan[p] = (plan[j][0], plan[p + 1][0], 0.5)
            fixed += 1
        elif d[j - 1] > 1.4 * med[j] and j >= 1 and len(plan[j - 1]) == 1 and len(plan[p]) == 1:
            plan[j] = (plan[j - 1][0], plan[p][0], 0.5)
            fixed += 1
    return plan, fixed


# a step under this share of its local median counts as a repeat for _fill_freezes (night 8: MOODY_FILL_RATIO to try
# a higher value on slow dark time-lapses, where near-repeats sit at ~0.45x)
FILL_RATIO = float(os.environ.get('MOODY_FILL_RATIO', '0.25'))


def _fill_freezes(a, plan, ok=None):
    """ok: mask of the OBS frames it may pick (the real-frame plan: game-frame images only, an in-between image is
    not a lost game frame). A freeze left after _repair_freezes: two picks of the same game frame with no double
    step next to it. In rain
    the step size is mostly the drops changing, which are new every frame, so a lost frame does not show as a
    double step (2026-12-06, night-6 cut: k_graves_rain and k_pond_drizzle each kept 2-3 such freezes while the TGA
    copy of the same render was smooth). Look between the neighbouring picks for the OBS frame that differs most
    from both sides of the repeat - the lost game frame - and pick it instead of the repeat; if there is none
    (the game never showed it), mix the neighbours."""
    import numpy as np
    plan = list(plan)
    d = _steps(_seq(a, plan))
    if len(d) < 16:
        return plan, 0
    med = _window_stat(d, 7, np.median)
    fixed = 0

    def dist(i, j):
        return float(np.abs(a[i].astype(np.float32) - a[j]).mean()) / 65535 * 1000
    for j in range(1, len(d) - 1):   # frame j + 1 repeats frame j
        p = j + 1
        if med[j] <= 0.15 or d[j] >= FILL_RATIO * med[j] or p + 1 >= len(plan):
            continue
        if any(len(plan[x]) != 1 for x in (j - 1, j, p, p + 1)):
            continue
        lo, hi = plan[j - 1][0], plan[p + 1][0]
        rep = plan[j][0]
        best, bi = 0.0, None
        for i in range(lo + 1, hi):
            if abs(i - rep) < 2 or abs(i - plan[p][0]) < 2 or (ok is not None and not ok[i]):
                continue
            m = min(dist(i, rep), dist(i, plan[p][0]), dist(i, lo), dist(i, hi))
            if m > best:
                best, bi = m, i
        if bi is not None and best > 0.5 * med[j]:
            if bi < min(rep, plan[p][0]):
                plan[j], plan[p] = (bi,), (rep,)
            else:
                plan[p] = (bi,)
        else:
            plan[p] = (plan[j][0], plan[p + 1][0], 0.5)
        fixed += 1
    return plan, fixed


def _plan_with_repairs(a, keep, ok=None):
    stale = _stale(a, keep)
    plan = [(k,) for k in keep]
    for j in stale:
        plan[j] = (keep[j - 1], keep[j + 1], 0.5)
    plan, frozen = _repair_freezes(a, plan)
    plan, filled = _fill_freezes(a, plan, ok)
    return plan, len(stale), frozen + filled


def _sidecar(out, **kw):
    """<out>.json next to the dedupe output: what the dedupe decided (MoodyBot qc.py gate dedupe.plan reads it)."""
    p = os.path.splitext(out)[0] + '.json'
    try:  # the video is already written: a failing sidecar must not fail the dedupe
        with open(p, 'w', encoding='utf-8') as f:
            json.dump(kw, f, indent=1, default=str)
    except (OSError, TypeError, ValueError) as e:
        print('  sidecar not written: %s' % e)
    return p


def _plan_stats(plan):
    return {'mixes': sum(1 for e in plan if len(e) == 3)}


def dedupe(path, out=None, thr=None, fps=60, lossless=False, window=True, enc='auto', frames=None, even=False,
           steps=True):
    """Keep one copy of every game frame in an OBS recording of a fixed-step render. The game (throttled by
    capture_frames) renders slower than OBS records, so each game frame shows up several times.
    Default (the render's frame count known): when the copy shows an in-between image after every game frame
    (night 7), exactly n game-frame images by dynamic programming over the images (_keep_real); else exactly n
    frame changes by dynamic programming (steps) or an even plan, whichever is smoother; stale frames replaced by a
    mix of their neighbours. --thr / --even / --threshold-only: the older threshold ways. Writes <out>.json too."""
    import numpy as np
    n = frames or render_frames(path)
    a, d = _luma(path)
    side = {'src': os.path.basename(path), 'frames': n, 'obs_frames': int(len(a))}
    if steps and n and thr is None and not even and window:
        start = int(np.argmax(d[:len(d) // 4])) + 1  # the camera cut to the shot's first key
        side['start'] = start
        keep = _keep_by_steps(d, n, start)
        plan, nst, nfr = _plan_with_repairs(a, keep)
        gaps = np.diff(keep)
        print('%s: %d OBS frames -> %d game frames (OBS frames %d-%d, run lengths %s); %d stale frames and %d '
              'freezes replaced by a mix of their neighbours' % (path, len(a), n, keep[0], keep[-1],
                                                 '%d-%d median %d' % (gaps.min(), gaps.max(), np.median(gaps)),
                                                 nst, nfr))
        # 2026-12-08: a copy that alternates game frame / in-between image: only the real-frame plan can be right
        # there (any other plan writes in-between images), and _irregular cannot tell the two kinds apart, so it
        # wins outright. Otherwise the path below runs unchanged.
        try:  # a failure in the new picker falls back to the old path (Fable review)
            real, ri = _keep_real(a, d, n, start)
            mask = ri.pop('real_frames', None)
            if real:
                pr, sr, fr = _plan_with_repairs(a, real, mask)
        except Exception as e:  # noqa: BLE001
            real, ri = None, {'why': 'picker failed (%s: %s): old path' % (type(e).__name__, e)}
        side['real'] = ri
        print('  real-frame picker: %s' % ri['why'])
        if real:
            ir, ist = _irregular(a, pr), _irregular(a, plan)
            print('  picked real (%d irregular steps, steps plan %d; stale %d, freezes %d)' % (ir, ist, sr, fr))
            res = _write_frames(path, out, pr, fps, lossless, enc)
            _sidecar(res, plan='real', irregular=ir, candidates={'real': ir, 'steps': ist}, stale=sr, freezes=fr,
                     **_plan_stats(pr), **side)
            return res
        # 2026-12-06: the steps DP loses on captures with long stalls (the Trosky clips, the ride), where n frames
        # placed evenly were smooth: build both, keep the plan with fewer irregular steps
        cands = [('steps', plan, nst, nfr)]
        for ev in ('clip', 'found'):
            try:
                k2 = _keep_by_diff(a, d, None, True, n, ev)
                if len(k2) == n:
                    p2, s2, f2 = _plan_with_repairs(a, k2)
                    cands.append(('even ' + ev, p2, s2, f2))
            except Exception as e:  # noqa: BLE001
                print('even %s failed: %s' % (ev, e))
        scored = [(_irregular(a, p), nm, p, s_, f_) for nm, p, s_, f_ in cands]
        for sc, nm, p, s_, f_ in scored:
            print('  candidate %-10s irregular steps %4d (stale %d, freezes %d)' % (nm, sc, s_, f_))
        sc, nm, plan, nst, nfr = min(scored, key=lambda x: x[0])
        # 2026-12-07 (user review of the night-7 cut): near a tie the steps plan wins. The evenly placed plans can
        # drift against the game's real cadence in a way the 320x180 luma does not see: in the drizzle clips (static
        # camera, rain the only motion) "even found" scored 0 against 1 / 5 against 6 irregular steps, but its picks
        # landed on repeats and skips in waves and the rain seemed to fade in and out (MoodyBot qc.py pulse on the
        # deduped clip: 1.50 / 1.50; the steps plan 1.28 / 1.21; the fixed-step frames themselves 1.20 / 1.19).
        # The steps plan follows the frame changes it found, so its picks cannot drift.
        st = scored[0]
        if nm != 'steps' and st[0] <= sc + STEPS_TIE:
            print('  steps within %d of %s: taking steps (no cadence drift)' % (STEPS_TIE, nm))
            sc, nm, plan, nst, nfr = st[0], 'steps', st[2], st[3], st[4]
        print('  picked %s (%d irregular steps)' % (nm, sc))
        res = _write_frames(path, out, plan, fps, lossless, enc)
        _sidecar(res, plan=nm, irregular=int(sc), candidates={c[1]: int(c[0]) for c in scored}, stale=int(nst),
                 freezes=int(nfr), **_plan_stats(plan), **side)
        return res
    keep = _keep_by_diff(a, d, thr, window, n, even)
    res = _write_frames(path, out, [(k,) for k in keep], fps, lossless, enc)
    _sidecar(res, plan=('even %s' % even) if even else 'threshold', irregular=None, candidates={}, stale=0, freezes=0,
             mixes=0, **side)
    return res


STEPS_TIE = 6   # irregular steps the steps plan may lose by and still win (see dedupe)


def _keep_by_diff(a, d, thr, window, n, even):
    """The older way: frame differences on a 320x180 luma are bimodal, the split is found in log space; noise
    steps, a wrong cadence estimate and stale frames (a jump back and forth looks like two steps) make the result
    jerky (2026-12-05: every Kuttenberg clip of the tour). Kept for --thr / --even and renders without a frame
    count."""
    import numpy as np
    if thr is None:  # Otsu on log10 of the differences
        thr = _otsu(d)
    keep = [0] + [i + 1 for i in np.nonzero(d > thr)[0]]
    if window:  # only the fixed-step stretch: there each game frame spans >= 2 OBS frames (median of 9 gaps)
        g = np.diff(keep)
        med = np.array([np.median(g[max(0, k - 4):k + 5]) for k in range(len(g))])
        inside = np.nonzero(med >= 2)[0]
        if len(inside):
            keep = keep[inside[0] + 1:inside[-1] + 1]
    # the render's frame count (showcase.py result json, or --frames): an upper bound and the check. More
    # candidates than game frames = noise above the threshold: keep the n largest steps. Fewer = frames OBS never
    # saw (two game frames inside one OBS interval: the game ran too fast / unevenly), they cannot be recovered.
    keep, filled = [int(k) for k in keep], 0
    span = None
    if n and even:
        # --even: placed evenly below, over the stretch between the first and the last frame found by difference
        # (where the render starts and ends is found reliably; inside, noise steps or a wrong cadence estimate
        # make jumps and freezes: 2026-12-05, 13 of 23 tour clips smoother this way)
        # even='clip': from the end of the free-running start to the clip end instead (better when the found
        # first / last frames are noise: both ways were best for some of the 23 night-5 clips)
        span = (keep[0], keep[-1]) if len(keep) > 10 and even != 'clip' else None
        keep = []
    if n and len(keep) > n:
        first, rest = keep[0], np.array(keep[1:])
        top = rest[np.argsort(d[rest - 1])[::-1][:n - 1]]
        keep = [first] + sorted(int(k) for k in top)
    elif n and len(keep) < n and len(keep) > 10:
        # frames that differ from their neighbour less than the encoder noise (a move easing out, slow clouds)
        # are not found by any threshold. The game runs at a steady pace while capturing, so a gap of k times
        # the usual cadence holds k-1 unseen frames: put them at the expected positions, up to n in all.
        cad = float(np.median(np.diff(keep)))
        out_ = [keep[0]]
        for a_, b_ in zip(keep, keep[1:]):
            k = int(round((b_ - a_) / cad)) if cad >= 3 else 1  # a steady pace only (jpg capture, ~8)
            for j in range(1, k):
                if len(keep) + filled < n:  # room left
                    out_.append(int(round(a_ + j * (b_ - a_) / k)))
                    filled += 1
            out_.append(b_)
        keep = out_
    elif n and len(keep) <= 10:  # also --even
        # no motion signal at all (a static camera in a dark scene: the game frames differ less than the encoder
        # noise, 2026-12-05 t_castle_moon: 5 of 720 found). The game runs at a steady pace while capturing: take n
        # frames evenly from the end of the free-running start (its jumps: eye adaptation, the camera cut) to the
        # end of the clip. Exact enough for a still view; a moving shot never gets here.
        if span:
            start, end = span
        else:
            med = float(np.median(d))
            head = np.nonzero(d[:len(d) // 5] > 10 * med)[0] if med > 0 else []
            start, end = (int(head[-1]) + 1 if len(head) else 0), len(a) - 1
        keep = [int(round(x)) for x in np.linspace(start, end, n)]
        filled = n
        print('%d frames placed evenly over OBS frames %d-%d' % (n, start, end))
    gaps = np.diff(keep)
    print('%d OBS frames -> %d game frames (threshold %.3f); gaps %s'
          % (len(a), len(keep), thr, {int(k): int(v) for k, v in zip(*np.unique(gaps, return_counts=True))}))
    if n:
        miss = n - len(keep)
        print('render: %d frames; %d found by difference, %d placed by cadence; %s'
              % (n, len(keep) - filled, filled, 'complete' if miss <= 0 else
                 '%d missing (%.1f %%): the motion jumps there (game too fast for OBS: render slower, jpg capture)'
                 % (miss, 100.0 * miss / n)))
    return keep


def _write_frames(path, out, plan, fps, lossless, enc):
    """Write the planned frames of an OBS copy: (i,) = OBS frame i, (i, j, t) = frames i and j mixed."""
    import numpy as np
    out = out or os.path.splitext(path)[0] + '_dedup.mkv'
    info = probe(path)
    pix = 'yuv420p10le' if info['pq'] else 'yuv420p'
    fsize = info['w'] * info['h'] * 3 // 2 * (2 if info['pq'] else 1)
    # an intermediate for the edit: high quality (cq 14 / crf 12), the edit encodes again
    venc = (['-c:v', 'ffv1', '-level', '3', '-slices', '16', '-g', '1', '-pix_fmt', pix] if lossless else
            video_enc(info['pq'], use_gpu(enc), cq=14, crf=12))
    # stderr off: the decoder is stopped once the plan is written (broken pipe); a short copy is caught below
    dec = subprocess.Popen(['ffmpeg', '-v', 'error'] + hwdec() + ['-i', path, '-an', '-f', 'rawvideo', '-pix_fmt', pix, '-'],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    enc = subprocess.Popen(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', pix, '-s',
                            '%dx%d' % (info['w'], info['h']), '-r', str(fps), '-i', '-', '-vf', tag_frames(info['pq'])] + venc +
                           [out], stdin=subprocess.PIPE)
    # an entry is written once the last OBS frame it needs is read; frames a later blend needs are held
    dt = np.uint8 if pix == 'yuv420p' else np.uint16
    last_use = {e[0]: p for p, e in enumerate(plan) if len(e) == 3}
    held, pos, i = {}, 0, 0
    while pos < len(plan):
        buf = dec.stdout.read(fsize)
        if len(buf) < fsize:
            break
        if i in last_use:
            held[i] = buf
        while pos < len(plan) and max(plan[pos][:2]) == i:
            e = plan[pos]
            if len(e) == 1:
                enc.stdin.write(buf)
            else:  # a frame no OBS frame shows: its neighbours mixed (PQ code values, small steps)
                a = np.frombuffer(held[e[0]], dt).astype(np.float32)
                b = np.frombuffer(buf, dt).astype(np.float32)
                enc.stdin.write(np.rint(a * (1 - e[2]) + b * e[2]).astype(dt).tobytes())
            pos += 1
        for k in [k for k in held if last_use[k] < pos]:
            del held[k]
        i += 1
    dec.stdout.close()
    enc.stdin.close()
    if enc.wait() or (dec.wait() and pos < len(plan)):
        raise SystemExit('dedupe: ffmpeg failed')
    if pos < len(plan):
        raise SystemExit('dedupe: the copy ended before frame %d of %d' % (pos, len(plan)))
    print(out, '%.2f s at %d fps' % (len(plan) / fps, fps))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('build')
    p.add_argument('edit')
    p.add_argument('-o', '--out')
    p.add_argument('--mode', choices=['sdr', 'pq'])
    p.add_argument('--keep', action='store_true', help='keep the FFV1 segments')
    p.add_argument('--enc', choices=['auto', 'gpu', 'cpu'], help='encoder (default: the edit list, else auto)')
    p = sub.add_parser('mix')
    p.add_argument('edit')
    p.add_argument('video')
    p.add_argument('-o', '--out')
    p = sub.add_parser('check')
    p.add_argument('video')
    p = sub.add_parser('sheet')
    p.add_argument('video')
    p.add_argument('--every', type=float, default=2.0)
    p.add_argument('-o', '--out')
    p = sub.add_parser('thumb')
    p.add_argument('still')
    p.add_argument('--title', required=True)
    p.add_argument('--sub')
    p.add_argument('-o', '--out')
    p = sub.add_parser('dedupe')
    p.add_argument('clip')
    p.add_argument('-o', '--out')
    p.add_argument('--thr', type=float)
    p.add_argument('--lossless', action='store_true')
    p.add_argument('--all', action='store_true', help='keep the free-running frames before / after the render')
    p.add_argument('--enc', choices=['auto', 'gpu', 'cpu'], default='auto')
    p.add_argument('--frames', type=int, help='frames of the render (default: from NN_<shot>_<pass>.json)')
    p.add_argument('--threshold-only', action='store_true',
                   help='the older way: frame changes by a threshold, no dynamic programming, no stale repair')
    p.add_argument('--even', nargs='?', const='found', choices=['found', 'clip'],
                   help='place the frames evenly over the render window (found: first to last frame found by '
                        'difference, the default; clip: free-running start to clip end); for clips whose '
                        'frame differences are noise; a game stall would be smeared over the clip')
    a = ap.parse_args()
    if a.cmd == 'build':
        build(a.edit, a.out, a.mode, a.keep, a.enc)
    elif a.cmd == 'mix':
        mix(a.edit, a.video, a.out)
    elif a.cmd == 'check':
        check(a.video)
    elif a.cmd == 'sheet':
        sheet(a.video, a.every, a.out)
    elif a.cmd == 'thumb':
        thumb(a.still, a.title, a.sub, a.out)
    else:
        dedupe(a.clip, a.out, a.thr, lossless=a.lossless, window=not a.all, enc=a.enc, frames=a.frames,
               even=a.even, steps=not a.threshold_only)


if __name__ == '__main__':
    sys.exit(main())
