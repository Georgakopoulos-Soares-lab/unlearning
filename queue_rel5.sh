#!/bin/bash
# queue_rel5.sh -- start the 500M regression-edit run once rel_ho (100M) and its follow-up are done,
# ONLY if rel_ho's verdict is A or B (forget <= 25%). If the method does not forget at 100M,
# scaling it is ~15 GPU-hours spent repeating the failure.
cd "$(dirname "$0")"
while pgrep -f 'run_regedit_heldout\.sh' >/dev/null; do sleep 120; done
V=$(grep -oE '\[follow\] rel_ho \(100M\): verdict [ABC]' logs/rel_ho_driver.out | tail -1 | awk '{print $NF}')
echo "[queue] rel_ho finished; verdict='${V:-none}'  $(date '+%m-%d %H:%M')"
case $V in
  A|B) echo "[queue] starting rel5_ho (500M)"; exec ./run_regedit_heldout_500M.sh ;;
  *)   echo "[queue] NOT starting 500M: rel_ho verdict '${V:-none}' (needs A or B)";;
esac
