"""Pack a MoodyLab dev tool and install it into the game's Mods folder.

Usage: python -I tools/build_mod.py <probe|bench|shot|all> [--game <KCD2 folder>] [--no-install] [--uninstall]
  The game folder comes from --game or the environment variable KCD2_GAME.
  probe   MoodyProbe (src/probe, mod id moodyprobe, mp_* commands; the old mwp_* names are aliases)
  bench   MoodyBench (src/bench, mod id moodybench, mb_* commands)
  shot    MoodyShot (src/shot, mod id moodyshot): the game state for tools/snap.py, read-only
  all     all three
  --uninstall removes the mod folder and its mod_order.txt line instead of building.
The pipeline itself is tools/_moodykit/luamod.py (generated from the MoodySuite toolkit).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _moodykit import luamod  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# name -> (source folder under src/, mod id); the Lua file is <mod id>.lua
MODS = {
    'probe': ('probe', 'moodyprobe'),
    'bench': ('bench', 'moodybench'),
    'shot': ('shot', 'moodyshot'),
}

if __name__ == '__main__':
    luamod.main(REPO, MODS, doc=__doc__)
