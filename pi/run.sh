#!/usr/bin/env bash
# 樹莓派（頻道 B）用的執行包裝：
#   自動更新（git pull）→ 一天只發一次 → 等網路 → 跑 radar.py → 成功才記錄「今天已發」
# crontab 可以排多個時段呼叫它；當天已成功發過的時段會自動略過，
# 所以 WiFi 斷線漏掉第一個時段時，下一個時段會補發，但不會重複發。
#
# 手動測試：  pi/run.sh                （照常規則）
#             FORCE=1 pi/run.sh        （忽略「今天已發」強制再發一次）
#             DRY_RUN=1 pi/run.sh      （只印不發，也不記錄）
set -u

main() {
  cd "$(dirname "$(readlink -f "$0")")/.." || exit 1
  local state="$PWD/.state" logs="$PWD/logs"
  mkdir -p "$state" "$logs"
  local today; today="$(TZ=Asia/Taipei date +%F)"
  exec >>"$logs/$today.log" 2>&1
  echo "=== $(date '+%F %T %Z') 開始 ==="

  # 防重疊：上一個時段還在跑就略過
  exec 9>"$state/lock"
  flock -n 9 || { echo "另一個執行中，略過"; return 0; }

  if [ "${FORCE:-0}" != 1 ] && [ "${DRY_RUN:-0}" != 1 ] \
     && [ "$(cat "$state/last_sent" 2>/dev/null)" = "$today" ]; then
    echo "今天（$today）已發過，略過"; return 0
  fi

  # 等網路（WiFi 剛醒／不穩），最多約 5 分鐘；不通就留給下一個時段
  local ok=0 i
  for i in 1 2 3 4 5 6 7 8 9 10; do
    # 有任何 HTTP 回應就算網路通（只在 DNS／連線失敗時重試）
    if curl -sS -o /dev/null --max-time 10 "${NET_CHECK_URL:-https://discord.com/}"; then ok=1; break; fi
    echo "網路未通（第 $i 次），30 秒後再試"; sleep 30
  done
  [ "$ok" = 1 ] || { echo "網路不通，放棄本時段"; return 1; }

  # 自動更新；失敗不擋，用目前版本照跑
  git pull --ff-only -q || echo "git pull 失敗，沿用目前版本"

  # venv + 依賴（requirements.txt 有變才重裝）
  [ -x .venv/bin/python ] || python3 -m venv .venv || return 1
  local req; req="$(sha256sum requirements.txt | cut -d' ' -f1)"
  if [ "$(cat "$state/req_hash" 2>/dev/null)" != "$req" ]; then
    .venv/bin/pip install -q -r requirements.txt && echo "$req" > "$state/req_hash" || return 1
  fi

  if [ "${DRY_RUN:-0}" = 1 ]; then
    .venv/bin/python radar.py --dry-run; return $?
  fi

  .venv/bin/python radar.py
  local rc=$?
  if [ "$rc" = 0 ]; then
    echo "$today" > "$state/last_sent"; echo "完成，已記錄今天已發"
  else
    echo "radar.py 失敗（exit $rc），留給下一個時段重試"
  fi

  find "$logs" -name '*.log' -mtime +30 -delete 2>/dev/null   # 只留 30 天 log
  return "$rc"
}

main "$@"
