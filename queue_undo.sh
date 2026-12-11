#!/bin/bash
# queue_undo.sh -- start the UNDO sweep once the 500M regression-edit run (rel5_ho) is finished.
#
# WHY QUEUED RATHER THAN CONCURRENT. One GPU. rel5_ho's editing pass is ~10-14 h and the UNDO
# sweep is ~20 h; sharing the device roughly doubles both and risks OOM at 500M, which is the
# run that cannot be cheaply redone.
#
# NO VERDICT GATE HERE, unlike queue_rel5.sh. UNDO's teacher is rel_ho (100M), which is already
# scored; the 500M run is a scaling check that does not feed this sweep. The only dependency is
# the GPU, so this waits for the process and then starts regardless of how rel5_ho scored.
cd "$(dirname "$0")"
while pgrep -f 'run_regedit_heldout_500M\.sh' >/dev/null; do sleep 120; done
echo "[queue] rel5_ho finished (or was not running); starting UNDO sweep  $(date '+%m-%d %H:%M')"
exec ./run_undo.sh
