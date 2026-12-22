#!/bin/bash
# Optional offline migration for the local WorkSwarm desktop layout.
# Run on the same machine and account, with WorkSwarm completely closed.
set -eu
umask 077
fail() { printf '%s\n' "$1" >&2; exit 1; }
base="${EXTENSION_STATE_DIR:-$HOME/.jiuwenswarm/extension/state}"
state="$base/science.discovery.research"
backup="$HOME/ScienceDiscovery-backup-0.9.249"
[[ "$base" == /* && "$HOME" == /* && -d "$base" && ! -L "$base" ]] || fail "未找到本机扩展状态目录，请核对 WorkSwarm 数据位置。"
for dir in "$state" "$state/sessions" "$backup" "$backup/sessions"; do
  [[ ! -L "$dir" ]] || fail "不支持符号链接目录。"
done
case "${1:-}" in
  backup)
    [[ -d "$state" ]] || fail "未找到 SD 状态，请先确认旧版本和数据目录。"
    src="$state"
    dest="$backup"
    [[ ! -e "$dest" ]] || fail "已有备份，请先移至其他位置。不会覆盖。"
    ;;
  restore)
    [[ -O "$backup" && -f "$backup/.complete" && ! -L "$backup/.complete" ]] || fail "未找到本账户的完整备份。"
    [[ "$(cat "$backup/.complete")" == "$state" ]] || fail "原状态目录不匹配。"
    src="$backup"
    dest="$state"
    ;;
  *) fail "彻底退出 WorkSwarm，再使用 bash sd-state.sh backup 或 bash sd-state.sh restore。" ;;
esac
files=()
for file in "$src/application.json" "$src"/sessions/*.json; do
  [[ -f "$file" && ! -L "$file" && -O "$file" ]] || continue
  files+=("${file#"$src"/}")
done
[[ ${#files[@]} -gt 0 ]] || fail "没有可复制的 SD 记录，未进行任何更改。"
if [[ "$1" == backup ]]; then mkdir -m 700 "$dest"; fi
mkdir -p "$dest/sessions"
count=0
skipped=0
for rel in "${files[@]}"; do
  if [[ -e "$dest/$rel" || -L "$dest/$rel" ]]; then
    ((skipped+=1))
    continue
  fi
  cp -n "$src/$rel" "$dest/$rel"
  cmp -s "$src/$rel" "$dest/$rel" || fail "复制校验失败，请保留备份并检查磁盘。"
  ((count+=1))
done
if [[ "$1" == backup ]]; then printf '%s\n' "$state" > "$backup/.complete"; fi
printf '已复制并校验 %d 份记录，跳过 %d 份已有记录。\n%s\n' "$count" "$skipped" "$dest"
