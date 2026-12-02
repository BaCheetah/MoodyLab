"""hdr_view.py - turn an HDR capture into an SDR review image + luminance stats.

Inputs (decoded with ffmpeg, no extra Python packages besides numpy):
  .mp4/.mkv/..    PQ (ST 2084) video, e.g. an OBS Rec.2100 PQ recording; --at picks the frame
  .exr            float RGB; --scale says what 1.0 means in nits (scRGB: 80)
  .jpg/.png --pq  8-bit image whose values are PQ (ST 2084) code values

View transform (meant to approximate what the HDR display shows, squeezed into SDR):
  nits -> divide by --white (paper white / UI brightness) -> extended Reinhard roll-off
  so that --peak maps to 1.0 -> sRGB. Hue is kept (luminance-ratio scaling).

Usage:
  python -I hdr_view.py clip.mp4 --at 1.5 --white 300 [--false]
  python -I hdr_view.py in.exr [--scale 80] [--white 200] [--peak 1000] [--width 1280] [--false] [-o out.png]
  python -I hdr_view.py shot.jpg --pq ...
"""
import argparse, json, os, subprocess, sys
import numpy as np


def probe_size(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height", "-of", "json", path], capture_output=True, text=True, check=True)
    s = json.loads(out.stdout)["streams"][0]
    return s["width"], s["height"]


def read_float(path):
    w, h = probe_size(path)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "rawvideo", "-pix_fmt", "gbrpf32le", "-"],
                         capture_output=True, check=True).stdout
    g, b, r = np.frombuffer(raw, np.float32).reshape(3, h, w)
    return np.stack([r, g, b], -1).astype(np.float64)


def read_8bit(path):
    w, h = probe_size(path)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(h, w, 3).astype(np.float64) / 255.0


VIDEO_EXT = (".mp4", ".mkv", ".mov", ".webm")


def read_video_frame(path, at):
    """One frame at `at` seconds as 16-bit RGB code values (0..1). Returns (rgb, transfer)."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height,color_transfer,color_primaries", "-of", "json", path],
                         capture_output=True, text=True, check=True)
    s = json.loads(out.stdout)["streams"][0]
    w, h = s["width"], s["height"]
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(at), "-i", path, "-frames:v", "1",
                          "-f", "rawvideo", "-pix_fmt", "rgb48le", "-"], capture_output=True, check=True).stdout
    rgb = np.frombuffer(raw, "<u2").reshape(h, w, 3).astype(np.float64) / 65535.0
    return rgb, s.get("color_transfer", "?"), s.get("color_primaries", "?")


def pq_to_nits(e):
    m1, m2, c1, c2, c3 = 0.1593017578125, 78.84375, 0.8359375, 18.8515625, 18.6875
    p = np.power(np.clip(e, 0, 1), 1 / m2)
    return 10000.0 * np.power(np.maximum(p - c1, 0) / (c2 - c3 * p), 1 / m1)


BT2020_TO_709 = np.array([[1.6605, -0.5876, -0.0728], [-0.1246, 1.1329, -0.0083], [-0.0182, -0.1006, 1.1187]])


def luminance(rgb):
    return rgb @ np.array([0.2126, 0.7152, 0.0722])


def srgb_encode(x):
    x = np.clip(x, 0, 1)
    return np.where(x <= 0.0031308, 12.92 * x, 1.055 * np.power(x, 1 / 2.4) - 0.055)


def false_color(nits):
    # bands: <1, 1-10, 10-50, 50-white.., 100-200, 200-400, 400-800, 800+
    edges = [1, 10, 50, 100, 200, 400, 800]
    cols = np.array([[0, 0, 0], [40, 40, 120], [40, 110, 200], [60, 170, 80], [200, 200, 60],
                     [240, 150, 40], [230, 50, 40], [255, 255, 255]], np.float64) / 255
    return cols[np.digitize(nits, edges)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("--pq", action="store_true", help="8-bit input holds PQ code values (BT.2020)")
    ap.add_argument("--scale", type=float, default=80.0, help="nits per 1.0 for float input (scRGB = 80)")
    ap.add_argument("--white", type=float, default=200.0, help="nits shown as SDR white")
    ap.add_argument("--peak", type=float, default=1000.0, help="display peak nits, rolled off to SDR 1.0")
    ap.add_argument("--at", type=float, default=0.0, help="video input: time in seconds")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--false", action="store_true", help="also write a false-colour nits map")
    ap.add_argument("-o", "--out")
    a = ap.parse_args()

    if a.src.lower().endswith(VIDEO_EXT):
        code, trc, prim = read_video_frame(a.src, a.at)
        print(f"video frame at {a.at} s, transfer {trc}, primaries {prim}")
        if trc != "smpte2084":
            sys.exit("not a PQ video: nothing to do")
        rgb = pq_to_nits(code)
        if prim == "bt2020":
            rgb = rgb @ BT2020_TO_709.T
    elif a.src.lower().endswith(".exr"):
        rgb = read_float(a.src) * a.scale
    elif a.pq:
        rgb = pq_to_nits(read_8bit(a.src)) @ BT2020_TO_709.T
    else:
        sys.exit("8-bit input needs --pq")
    rgb = np.maximum(rgb, 0)
    nits = luminance(rgb)

    q = np.percentile(nits, [1, 50, 90, 99, 99.9])
    print(f"{os.path.basename(a.src)}  {rgb.shape[1]}x{rgb.shape[0]}")
    print("nits  p1 %.2f  median %.1f  p90 %.1f  p99 %.1f  p99.9 %.1f  max %.1f" % (*q, nits.max()))
    for t in (a.white, 400, a.peak):
        print(f"  above {t:.0f} nits: {100 * (nits > t).mean():.2f} %")

    # extended Reinhard on luminance, white point = peak/white
    Lw = a.peak / a.white
    L = nits / a.white
    Ld = L * (1 + L / (Lw * Lw)) / (1 + L)
    sdr = rgb / a.white * (Ld / np.maximum(L, 1e-9))[..., None]
    img = (srgb_encode(sdr) * 255 + 0.5).astype(np.uint8)

    base = a.out or os.path.splitext(a.src)[0] + "_view.png"
    write(img, base, a.width)
    print("wrote", base)
    if a.false:
        fc = (false_color(nits) * 255).astype(np.uint8)
        fpath = os.path.splitext(base)[0] + "_nits.png"
        write(fc, fpath, a.width)
        print("wrote", fpath, "(black<1, navy<10, blue<50, green<100, yellow<200, orange<400, red<800, white>=800)")


def write(img, path, width):
    h, w, _ = img.shape
    vf = ["-vf", f"scale={width}:-1"] if width and width < w else []
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}",
                    "-i", "-", *vf, path], input=img.tobytes(), check=True)


if __name__ == "__main__":
    main()
