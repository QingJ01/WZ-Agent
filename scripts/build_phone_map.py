"""Rebuild the navigation calibration for the 2400x1080 training layout."""

import argparse
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="新地图目录，不覆盖现有地图")
    parser.add_argument(
        "--revision", choices=("1", "2", "3", "4"), default="1",
        help="1 历史标定，2 野区西侧墙角，3 另校准下路二塔北墙，4 修正己方泉水边界",
    )
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from wzry_ai.resources.maps import Anchors, NavigationMap, build_map

    grid = NavigationMap.load().layers.binary_grid.copy()
    if grid.shape != (210, 210):
        raise ValueError("底图尺寸变更，请重新标定高地塔")
    grid[175, 57] = 1  # Allied high-ground tower centre, before obstacle expansion.
    if args.revision in {"2", "3", "4"}:
        # Observed on grass at (67.5,227.5) after dismount. Trim the west
        # tip only, retaining the continuous wall to the east and its padding.
        grid[125:130, 31:35] = 0
    if args.revision in {"3", "4"}:
        # Phone frame 8873 shows the wall north of (172,301), with the
        # friendly tower to the south. Preserve the tip and the west join.
        grid[161:167, 91:100] = grid[166:172, 91:100].copy()
        grid[167:172, 91:100] = 0
        grid[175, 99] = 1
    if args.revision == "4":
        # The phone shows a living, healing player at (32–33, 332–334).
        # This is the flat bottom crop of the base map. Allow only columns
        # 12–13 there after the normal three-cell obstacle expansion.
        grid[185:191, 9:17] = 0
    manifest = build_map(grid, args.output, anchors=Anchors((12, 0, 359, 374)))
    print(manifest["id"])


if __name__ == "__main__":
    main()
