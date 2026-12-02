"""Pack a MoodyLab dev tool and install it into the game's Mods folder.

Usage: python -I tools/build_mod.py <probe|bench|all> [--game <KCD2 folder>] [--no-install] [--uninstall]
  The game folder comes from --game or the environment variable KCD2_GAME.
  probe   MoodyWeatherProbe (src/probe, mod id moodyweatherprobe, mwp_* commands)
  bench   MoodyBench (src/bench, mod id moodybench, mb_* commands)
  all     both
  --uninstall removes the mod folder and its mod_order.txt line instead of building.
"""
import argparse
import os
import shutil
import subprocess
import sys
import zipfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# name -> (source folder, mod id); the Lua file is <mod id>.lua
MODS = {
    'probe': ('probe', 'moodyweatherprobe'),
    'bench': ('bench', 'moodybench'),
}
GAME_ENV = 'KCD2_GAME'


def game_running():
    if os.name != 'nt':
        return False
    out = subprocess.run(['tasklist', '/FI', 'IMAGENAME eq KingdomCome.exe'],
                         capture_output=True, text=True).stdout
    return 'KingdomCome.exe' in out


def build(src, mod_id, dist):
    os.makedirs(os.path.join(dist, 'Data'), exist_ok=True)
    pak = os.path.join(dist, 'Data', mod_id + '.pak')
    with zipfile.ZipFile(pak, 'w', zipfile.ZIP_DEFLATED) as z:
        z.write(os.path.join(src, mod_id + '.lua'), 'Scripts/Mods/' + mod_id + '.lua')
    shutil.copyfile(os.path.join(src, 'mod.manifest'), os.path.join(dist, 'mod.manifest'))
    return pak


def read_order(mods):
    order = os.path.join(mods, 'mod_order.txt')
    lines = open(order, encoding='utf-8').read().splitlines() if os.path.exists(order) else []
    return order, [l for l in lines if l.strip()]


def write_order(order, lines):
    open(order, 'w', encoding='utf-8', newline='\n').write('\n'.join(lines) + '\n')


def mods_folder(game):
    mods = os.path.join(game, 'Mods')
    if not os.path.isdir(mods):
        sys.exit('Mods folder not found: ' + mods)
    if game_running():
        sys.exit('KingdomCome.exe is running and locks the pak: close the game first.')
    return mods


def install(mod_id, dist, game):
    mods = mods_folder(game)
    target = os.path.join(mods, mod_id)
    os.makedirs(os.path.join(target, 'Data'), exist_ok=True)
    shutil.copyfile(os.path.join(dist, 'Data', mod_id + '.pak'), os.path.join(target, 'Data', mod_id + '.pak'))
    shutil.copyfile(os.path.join(dist, 'mod.manifest'), os.path.join(target, 'mod.manifest'))
    order, lines = read_order(mods)
    if mod_id not in [l.strip() for l in lines]:
        write_order(order, lines + [mod_id])
        print('mod_order.txt: added ' + mod_id)
    print('installed: ' + target)


def uninstall(mod_id, game):
    mods = mods_folder(game)
    target = os.path.join(mods, mod_id)
    if os.path.isdir(target):
        shutil.rmtree(target)
        print('removed: ' + target)
    order, lines = read_order(mods)
    keep = [l for l in lines if l.strip() != mod_id]
    if len(keep) != len(lines):
        write_order(order, keep)
        print('mod_order.txt: removed ' + mod_id)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('mod', choices=sorted(MODS) + ['all'])
    ap.add_argument('--game', default=os.environ.get(GAME_ENV),
                    help='KCD2 install folder (default: $%s)' % GAME_ENV)
    ap.add_argument('--no-install', action='store_true')
    ap.add_argument('--uninstall', action='store_true')
    a = ap.parse_args()
    names = sorted(MODS) if a.mod == 'all' else [a.mod]
    needs_game = a.uninstall or not a.no_install
    if needs_game and not a.game:
        sys.exit('No game folder: pass --game <KCD2 folder> or set %s (or use --no-install).' % GAME_ENV)
    for name in names:
        folder, mod_id = MODS[name]
        if a.uninstall:
            uninstall(mod_id, a.game)
            continue
        dist = os.path.join(REPO, 'dist', mod_id)
        print('built: ' + build(os.path.join(REPO, 'src', folder), mod_id, dist))
        if not a.no_install:
            install(mod_id, dist, a.game)


if __name__ == '__main__':
    main()
